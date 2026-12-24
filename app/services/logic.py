import logging
from datetime import datetime, timezone
from urllib.parse import quote
from uuid import UUID

from app.config import get_settings
from app.schemas import (
    IncidentRecord,
    IncidentRequest,
    IncidentResponse,
    LocationSnapshot,
)
from app.services import db_service
from app.services.gemini_service import assess_risk
from app.services.telegram_service import TelegramDeliveryError, send_alert


logger = logging.getLogger(__name__)


def queue_incident(incident: IncidentRequest) -> IncidentResponse:
    alert = db_service.create_queued_incident(incident)
    return IncidentResponse(alert=alert, risk_assessment_source="pending")


async def process_due_incidents() -> int:
    processed = 0
    for incident_id in db_service.get_due_incident_ids(datetime.now(timezone.utc)):
        if not db_service.claim_alert_dispatch(incident_id):
            continue
        await _dispatch_claimed_incident(incident_id)
        processed += 1
    return processed


async def _dispatch_claimed_incident(incident_id: UUID) -> None:
    record = db_service.get_incident(incident_id)
    if record is None or record.status != "sending":
        raise RuntimeError("Claimed incident is missing from storage")
    incident = _incident_request_from_record(record)
    contact = db_service.get_first_enabled_contact()
    if contact is None or contact.telegram_chat_id is None:
        db_service.set_incident_status(incident_id, "failed")
        logger.error(
            "Incident %s could not be delivered: no linked Telegram contact",
            incident_id,
        )
    else:
        token, _ = db_service.create_incident_contact_link(
            incident_id, contact.id
        )
        settings = get_settings()
        link = (
            f"{settings.app_base_url.rstrip('/')}/contact/{incident_id}"
            f"#token={quote(token, safe='')}"
        )
        message = _alert_message(incident_id, incident, link)
        if settings.telegram_bot_token is None:
            db_service.set_incident_status(incident_id, "failed")
            logger.error(
                "Incident %s could not be delivered: Telegram bot is not configured",
                incident_id,
            )
        else:
            try:
                await send_alert(
                    settings.telegram_bot_token,
                    contact.telegram_chat_id,
                    message,
                    str(incident_id),
                )
            except TelegramDeliveryError:
                db_service.set_incident_status(incident_id, "failed")
                logger.exception("Telegram delivery failed for incident %s", incident_id)
            else:
                db_service.set_incident_status(incident_id, "delivered")

    assessment, source = assess_risk(incident)
    db_service.save_risk_assessment(incident_id, assessment, source)


def _incident_request_from_record(record: IncidentRecord) -> IncidentRequest:
    timer_events = [
        {
            **event.data,
            "occurred_at": event.occurred_at,
        }
        for event in record.events
        if event.event_type == "timer"
    ]
    button_presses = [
        {
            **event.data,
            "occurred_at": event.occurred_at,
        }
        for event in record.events
        if event.event_type == "button"
    ]
    location_events = [
        event for event in record.events if event.event_type == "location"
    ]
    latest_location = (
        max(location_events, key=lambda event: event.occurred_at)
        if location_events
        else None
    )
    location = (
        LocationSnapshot.model_validate(
            {**latest_location.data, "captured_at": latest_location.occurred_at}
        )
        if latest_location is not None
        else None
    )
    return IncidentRequest(
        timer_events=timer_events,
        button_presses=button_presses,
        location=location,
    )


def _alert_message(
    incident_id: UUID, incident: IncidentRequest, contact_url: str
) -> str:
    location = (
        f"{incident.location.latitude}, {incident.location.longitude}"
        if incident.location is not None
        else "No location available"
    )
    return (
        f"Safety alert for incident {incident_id}.\n"
        f"Location: {location}\n"
        "Please contact the user and follow your emergency plan.\n"
        f"Incident details: {contact_url}"
    )
