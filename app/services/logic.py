import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from uuid import UUID

from app.config import get_settings
from app.schemas import (
    ContactRecord,
    IncidentRecord,
    IncidentRequest,
    IncidentResponse,
    LocationSnapshot,
)
from app.services import db_service
from app.services.gemini_service import assess_risk
from app.services.telegram_service import TelegramDeliveryError, send_alert


logger = logging.getLogger(__name__)
_RESPONSE_WINDOW = timedelta(seconds=60)
_MAX_ESCALATION_ROUNDS = 3
_UNREACHABLE_AFTER = timedelta(seconds=60)


def queue_incident(incident: IncidentRequest) -> IncidentResponse:
    alert = db_service.create_queued_incident(incident)
    return IncidentResponse(alert=alert, risk_assessment_source="pending")


async def process_due_incidents() -> int:
    processed = 0
    now = datetime.now(timezone.utc)
    db_service.expire_due_check_in_timer(
        now, int(_UNREACHABLE_AFTER.total_seconds())
    )
    for incident_id in db_service.get_due_incident_ids(now):
        record = db_service.get_incident(incident_id)
        if record is None:
            continue
        if record.status == "queued":
            if not db_service.claim_alert_dispatch(incident_id):
                continue
            await _dispatch_claimed_incident(incident_id)
            processed += 1
        elif record.status in {"accepted", "no_response"}:
            if not db_service.claim_due_escalation(
                incident_id, datetime.now(timezone.utc)
            ):
                continue
            await _dispatch_escalation(incident_id)
            processed += 1
    return processed


async def _dispatch_claimed_incident(incident_id: UUID) -> None:
    record = db_service.get_incident(incident_id)
    if record is None:
        raise RuntimeError("Claimed incident is missing from storage")
    if record.status in {"closed", "responding"}:
        return
    if record.status != "sending":
        raise RuntimeError("Claimed incident is no longer being dispatched")
    incident = _incident_request_from_record(record)
    reachability = _timer_reachability(record)
    contacts = db_service.get_linked_enabled_contacts()
    if not contacts:
        db_service.set_incident_status(incident_id, "failed")
        logger.error(
            "Incident %s could not be delivered: no linked Telegram contact",
            incident_id,
        )
    else:
        await _send_contact_attempt(
            incident_id, incident, contacts[0], 1, 1, reachability
        )

    assessment, source = assess_risk(incident)
    db_service.save_risk_assessment(incident_id, assessment, source)


async def _dispatch_escalation(incident_id: UUID) -> None:
    record = db_service.get_incident(incident_id)
    if record is None or record.status != "sending":
        return
    contacts = db_service.get_linked_enabled_contacts()
    attempts = record.contact_attempts
    next_attempt_number = max(
        (attempt.attempt_number for attempt in attempts), default=0
    ) + 1
    if not contacts or next_attempt_number > len(contacts) * _MAX_ESCALATION_ROUNDS:
        db_service.set_incident_status(incident_id, "no_response")
        return

    contact_index = (next_attempt_number - 1) % len(contacts)
    round_number = (next_attempt_number - 1) // len(contacts) + 1
    await _send_contact_attempt(
        incident_id,
        _incident_request_from_record(record),
        contacts[contact_index],
        next_attempt_number,
        round_number,
        _timer_reachability(record),
    )


async def _send_contact_attempt(
    incident_id: UUID,
    incident: IncidentRequest,
    contact: ContactRecord,
    attempt_number: int,
    round_number: int,
    reachability: str | None = None,
) -> None:
    if contact.telegram_chat_id is None:
        raise RuntimeError("Only linked contacts can receive alert attempts")
    db_service.create_contact_attempt(
        incident_id, contact, attempt_number, round_number
    )
    token, _ = db_service.create_incident_contact_link(incident_id, contact.id)
    record = db_service.get_incident(incident_id)
    if record is None:
        raise RuntimeError("Incident is missing before Telegram delivery")
    if record.status in {"closed", "responding"}:
        db_service.set_contact_attempt_status(
            incident_id, attempt_number, "failed"
        )
        return
    if record.status != "sending":
        raise RuntimeError("Incident is no longer being dispatched")
    settings = get_settings()
    link = (
        f"{settings.app_base_url.rstrip('/')}/contact/{incident_id}"
        f"#token={quote(token, safe='')}"
    )
    message = _alert_message(incident_id, incident, link, reachability)
    if settings.telegram_bot_token is None:
        db_service.set_contact_attempt_status(
            incident_id, attempt_number, "failed"
        )
        db_service.set_incident_status(incident_id, "failed")
        logger.error(
            "Incident %s could not be delivered: Telegram bot is not configured",
            incident_id,
        )
        return

    try:
        await send_alert(
            settings.telegram_bot_token,
            contact.telegram_chat_id,
            message,
            str(incident_id),
        )
    except TelegramDeliveryError:
        db_service.set_contact_attempt_status(
            incident_id, attempt_number, "failed"
        )
        db_service.set_incident_status(incident_id, "failed")
        logger.exception("Telegram delivery failed for incident %s", incident_id)
    else:
        accepted_at = datetime.now(timezone.utc)
        db_service.set_contact_attempt_status(
            incident_id,
            attempt_number,
            "accepted",
            accepted_at + _RESPONSE_WINDOW,
        )
        db_service.set_incident_status(incident_id, "accepted")


def _incident_request_from_record(record: IncidentRecord) -> IncidentRequest:
    timer_events = [
        {
            "event": event.data["event"],
            "occurred_at": event.occurred_at,
        }
        for event in record.events
        if event.event_type == "timer" and "event" in event.data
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
        timer_events=timer_events[-50:],
        button_presses=button_presses,
        location=location,
    )


def _timer_reachability(record: IncidentRecord) -> str | None:
    missed_event = next(
        (
            event
            for event in record.events
            if event.event_type == "timer"
            and event.data.get("event") == "missed"
        ),
        None,
    )
    reachability = missed_event.data.get("reachability") if missed_event else None
    return reachability if isinstance(reachability, str) else None


def _alert_message(
    incident_id: UUID,
    incident: IncidentRequest,
    contact_url: str,
    reachability: str | None = None,
) -> str:
    location = (
        f"{incident.location.latitude}, {incident.location.longitude} "
        f"(captured at {incident.location.captured_at.isoformat()})"
        if incident.location is not None
        else "No location available"
    )
    status_line = (
        "User status: unreachable; no app signal for at least 60 seconds.\n"
        if reachability == "unreachable"
        else (
            "User status: recently reachable; the timer received an app signal "
            "within the last 60 seconds.\n"
            if reachability == "reachable"
            else ""
        )
    )
    return (
        f"Safety alert for incident {incident_id}.\n"
        f"{status_line}"
        f"Last known location: {location}\n"
        "Please contact the user and follow your emergency plan.\n"
        f"Incident details: {contact_url}"
    )
