import asyncio
import logging
from datetime import datetime, timezone
from urllib.parse import quote
from uuid import UUID

from app.config import get_settings
from app.schemas import IncidentRequest, IncidentResponse, LocationSnapshot
from app.services import db_service
from app.services.gemini_service import assess_risk
from app.services.telegram_service import TelegramDeliveryError, send_alert


logger = logging.getLogger(__name__)


def queue_incident(incident: IncidentRequest) -> IncidentResponse:
    alert = db_service.create_queued_incident(incident)
    return IncidentResponse(alert=alert, risk_assessment_source="pending")


async def complete_queued_incident(
    incident_id: UUID, incident: IncidentRequest
) -> None:
    record = db_service.get_incident(incident_id)
    if record is None or record.cancel_deadline is None:
        raise RuntimeError("Queued incident is missing its cancellation deadline")

    delay = (record.cancel_deadline - datetime.now(timezone.utc)).total_seconds()
    if delay > 0:
        await asyncio.sleep(delay)
    if not db_service.claim_alert_dispatch(incident_id):
        return

    incident = _include_latest_location(incident_id, incident)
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


def _include_latest_location(
    incident_id: UUID, incident: IncidentRequest
) -> IncidentRequest:
    record = db_service.get_incident(incident_id)
    location_events = (
        [event for event in record.events if event.event_type == "location"]
        if record is not None
        else []
    )
    if not location_events:
        return incident
    latest = max(location_events, key=lambda event: event.occurred_at)
    location = LocationSnapshot.model_validate(
        {**latest.data, "captured_at": latest.occurred_at}
    )
    return incident.model_copy(update={"location": location})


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
