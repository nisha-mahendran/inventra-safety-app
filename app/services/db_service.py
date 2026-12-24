import json
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

from supabase import Client, create_client

from app.config import get_settings
from app.schemas import (
    AlertReceipt,
    ContactRecord,
    IncidentEvent,
    IncidentRecord,
    IncidentRequest,
    LocationSnapshot,
    RiskAssessment,
)
from app.services.access_service import token_hash


_CANCEL_WINDOW = timedelta(seconds=5)
_CONTACT_LINK_LIFETIME = timedelta(minutes=15)
_SAMPLE_DATA_PATH = Path(__file__).resolve().parents[2] / "data" / "sample.json"


def _load_sample_data() -> tuple[dict[UUID, IncidentRecord], list[ContactRecord]]:
    sample_data = json.loads(_SAMPLE_DATA_PATH.read_text(encoding="utf-8"))
    incidents = {
        record.incident_id: record
        for record in (
            IncidentRecord.model_validate(item)
            for item in sample_data["incidents"]
        )
    }
    contacts = [
        ContactRecord.model_validate(item) for item in sample_data["contacts"]
    ]
    return incidents, contacts


_demo_incidents, _demo_contacts = _load_sample_data()
_demo_incident_links: dict[str, tuple[UUID, UUID, datetime]] = {}
_demo_contact_invites: dict[str, tuple[UUID, datetime]] = {}


def _client() -> Client | None:
    settings = get_settings()
    if settings.supabase_url is None or settings.supabase_service_role_key is None:
        return None
    return create_client(settings.supabase_url, settings.supabase_service_role_key)


def _events_for_incident(incident: IncidentRequest) -> list[IncidentEvent]:
    events: list[IncidentEvent] = []
    for item in incident.timer_events:
        events.append(
            IncidentEvent(
                id=uuid4(),
                event_type="timer",
                occurred_at=item.occurred_at,
                data={"event": item.event},
            )
        )
    if incident.location is not None:
        events.append(
            IncidentEvent(
                id=uuid4(),
                event_type="location",
                occurred_at=incident.location.captured_at,
                data={
                    "latitude": incident.location.latitude,
                    "longitude": incident.location.longitude,
                },
            )
        )
    for item in incident.button_presses:
        events.append(
            IncidentEvent(
                id=uuid4(),
                event_type="button",
                occurred_at=item.occurred_at,
                data={"button": item.button},
            )
        )
    return events


def create_queued_incident(incident: IncidentRequest) -> AlertReceipt:
    incident_id = uuid4()
    created_at = datetime.now(timezone.utc)
    cancel_deadline = created_at + _CANCEL_WINDOW
    events = _events_for_incident(incident)
    client = _client()

    if client is None:
        _demo_incidents[incident_id] = IncidentRecord(
            incident_id=incident_id,
            created_at=created_at,
            status="queued",
            events=events,
            cancel_deadline=cancel_deadline,
        )
    else:
        incident_result = (
            client.table("incidents")
            .insert(
                {
                    "id": str(incident_id),
                    "created_at": created_at.isoformat(),
                    "cancel_deadline": cancel_deadline.isoformat(),
                    "status": "queued",
                }
            )
            .select("id")
            .execute()
        )
        if not incident_result.data:
            raise RuntimeError("Incident was not saved to Supabase")
        if events:
            event_result = client.table("events").insert(
                [
                    {
                        "id": str(event.id),
                        "incident_id": str(incident_id),
                        "event_type": event.event_type,
                        "occurred_at": event.occurred_at.isoformat(),
                        "data": event.data,
                    }
                    for event in events
                ]
            ).select("id").execute()
            if len(event_result.data) != len(events):
                raise RuntimeError("Incident events were not all saved to Supabase")

    return AlertReceipt(
        incident_id=incident_id,
        status="queued",
        queued_at=created_at,
    )


def add_incident_location(
    incident_id: UUID, location: LocationSnapshot
) -> bool:
    record = get_incident(incident_id)
    if record is None or record.status not in {
        "queued",
        "sending",
        "delivered",
        "responding",
    }:
        return False

    event = IncidentEvent(
        id=uuid4(),
        event_type="location",
        occurred_at=location.captured_at,
        data={
            "latitude": location.latitude,
            "longitude": location.longitude,
        },
    )
    client = _client()
    if client is None:
        current = _demo_incidents.get(incident_id)
        if current is None or current.status not in {
            "queued",
            "sending",
            "delivered",
            "responding",
        }:
            return False
        _demo_incidents[incident_id] = current.model_copy(
            update={"events": [*current.events, event]}
        )
        return True

    result = (
        client.table("events")
        .insert(
            {
                "id": str(event.id),
                "incident_id": str(incident_id),
                "event_type": event.event_type,
                "occurred_at": event.occurred_at.isoformat(),
                "data": event.data,
            }
        )
        .select("id")
        .execute()
    )
    if not result.data:
        raise RuntimeError("Incident location was not saved to Supabase")
    return True


def save_risk_assessment(
    incident_id: UUID,
    assessment: RiskAssessment,
    source: Literal["gemini", "fallback"],
) -> None:
    client = _client()
    if client is None:
        record = _demo_incidents.get(incident_id)
        if record is None:
            raise RuntimeError("Incident is missing from demo storage")
        _demo_incidents[incident_id] = record.model_copy(
            update={
                "risk_assessment": assessment,
                "risk_assessment_source": source,
            }
        )
        return

    result = (
        client.table("incidents")
        .update(
            {
                "risk_assessment": assessment.model_dump(mode="json"),
                "risk_assessment_source": source,
            }
        )
        .eq("id", str(incident_id))
        .select("id")
        .execute()
    )
    if not result.data:
        raise RuntimeError("Risk assessment was not saved to Supabase")


def get_incident(incident_id: UUID) -> IncidentRecord | None:
    client = _client()
    if client is None:
        record = _demo_incidents.get(incident_id)
        return record.model_copy(deep=True) if record is not None else None

    incident_result = (
        client.table("incidents")
        .select(
            "id,created_at,status,risk_assessment,risk_assessment_source,cancel_deadline"
        )
        .eq("id", str(incident_id))
        .limit(1)
        .execute()
    )
    incident_rows: list[dict[str, Any]] = incident_result.data
    if not incident_rows:
        return None

    row = incident_rows[0]
    event_result = (
        client.table("events")
        .select("id,event_type,occurred_at,data")
        .eq("incident_id", str(incident_id))
        .order("occurred_at")
        .execute()
    )
    risk_data = row["risk_assessment"]
    return IncidentRecord(
        incident_id=UUID(str(row["id"])),
        created_at=row["created_at"],
        status=row["status"],
        events=[IncidentEvent.model_validate(event) for event in event_result.data],
        risk_assessment=(
            RiskAssessment.model_validate(risk_data) if risk_data is not None else None
        ),
        risk_assessment_source=row["risk_assessment_source"],
        cancel_deadline=row["cancel_deadline"],
    )


def get_contacts() -> list[ContactRecord]:
    client = _client()
    if client is None:
        return [contact.model_copy(deep=True) for contact in _demo_contacts]

    result = (
        client.table("contacts")
        .select("id,display_name,relationship,priority,telegram_chat_id,enabled")
        .order("priority")
        .execute()
    )
    return [ContactRecord.model_validate(row) for row in result.data]


def get_first_enabled_contact() -> ContactRecord | None:
    contacts = [contact for contact in get_contacts() if contact.enabled]
    return min(contacts, key=lambda contact: contact.priority, default=None)


def create_incident_contact_link(
    incident_id: UUID, contact_id: UUID
) -> tuple[str, datetime]:
    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + _CONTACT_LINK_LIFETIME
    hashed_token = token_hash(token)
    client = _client()
    if client is None:
        _demo_incident_links[hashed_token] = (incident_id, contact_id, expires_at)
    else:
        result = client.table("incident_contact_links").insert(
            {
                "token_hash": hashed_token,
                "incident_id": str(incident_id),
                "contact_id": str(contact_id),
                "expires_at": expires_at.isoformat(),
            }
        ).select("token_hash").execute()
        if not result.data:
            raise RuntimeError("Contact access link was not saved to Supabase")
    return token, expires_at


def get_contact_incident(
    incident_id: UUID, token: str
) -> tuple[IncidentRecord, ContactRecord] | None:
    hashed_token = token_hash(token)
    now = datetime.now(timezone.utc)
    client = _client()
    if client is None:
        link = _demo_incident_links.get(hashed_token)
        if link is None or link[0] != incident_id or link[2] <= now:
            return None
        record = get_incident(incident_id)
        contact = next((item for item in get_contacts() if item.id == link[1]), None)
        return (record, contact) if record is not None and contact is not None else None

    result = (
        client.table("incident_contact_links")
        .select("contact_id")
        .eq("token_hash", hashed_token)
        .eq("incident_id", str(incident_id))
        .gt("expires_at", now.isoformat())
        .limit(1)
        .execute()
    )
    if not result.data:
        return None
    contact_id = UUID(str(result.data[0]["contact_id"]))
    contact = next((item for item in get_contacts() if item.id == contact_id), None)
    record = get_incident(incident_id)
    return (record, contact) if record is not None and contact is not None else None


def cancel_incident(incident_id: UUID) -> bool:
    now = datetime.now(timezone.utc)
    client = _client()
    if client is None:
        record = _demo_incidents.get(incident_id)
        if (
            record is None
            or record.status != "queued"
            or record.cancel_deadline is None
            or record.cancel_deadline < now
        ):
            return False
        _demo_incidents[incident_id] = record.model_copy(
            update={"status": "cancelled"}
        )
        return True

    result = (
        client.table("incidents")
        .update({"status": "cancelled"})
        .eq("id", str(incident_id))
        .eq("status", "queued")
        .gte("cancel_deadline", now.isoformat())
        .select("id")
        .execute()
    )
    return bool(result.data)


def claim_alert_dispatch(incident_id: UUID) -> bool:
    now = datetime.now(timezone.utc)
    client = _client()
    if client is None:
        record = _demo_incidents.get(incident_id)
        if (
            record is None
            or record.status != "queued"
            or record.cancel_deadline is None
            or record.cancel_deadline > now
        ):
            return False
        _demo_incidents[incident_id] = record.model_copy(update={"status": "sending"})
        return True

    result = (
        client.table("incidents")
        .update({"status": "sending"})
        .eq("id", str(incident_id))
        .eq("status", "queued")
        .lte("cancel_deadline", now.isoformat())
        .select("id")
        .execute()
    )
    return bool(result.data)


def get_due_incident_ids(now: datetime, limit: int = 100) -> list[UUID]:
    client = _client()
    if client is None:
        due_records = sorted(
            (
                record
                for record in _demo_incidents.values()
                if record.status == "queued"
                and record.cancel_deadline is not None
                and record.cancel_deadline <= now
            ),
            key=lambda record: record.cancel_deadline,
        )
        return [record.incident_id for record in due_records[:limit]]

    result = (
        client.table("incidents")
        .select("id")
        .eq("status", "queued")
        .lte("cancel_deadline", now.isoformat())
        .order("cancel_deadline")
        .limit(limit)
        .execute()
    )
    return [UUID(str(row["id"])) for row in result.data]


def set_incident_status(
    incident_id: UUID,
    status: Literal["delivered", "responding", "failed"],
) -> None:
    client = _client()
    if client is None:
        record = _demo_incidents.get(incident_id)
        if record is None:
            raise RuntimeError("Incident is missing from demo storage")
        _demo_incidents[incident_id] = record.model_copy(update={"status": status})
        return

    result = (
        client.table("incidents")
        .update({"status": status})
        .eq("id", str(incident_id))
        .select("id")
        .execute()
    )
    if not result.data:
        raise RuntimeError("Incident status was not saved to Supabase")


def respond_to_contact(incident_id: UUID, token: str) -> bool:
    access = get_contact_incident(incident_id, token)
    if access is None or access[0].status != "delivered":
        return False
    client = _client()
    if client is None:
        record = _demo_incidents[incident_id]
        _demo_incidents[incident_id] = record.model_copy(
            update={"status": "responding"}
        )
        return True

    result = (
        client.table("incidents")
        .update({"status": "responding"})
        .eq("id", str(incident_id))
        .eq("status", "delivered")
        .select("id")
        .execute()
    )
    return bool(result.data)


def create_contact_invite(contact_id: UUID) -> tuple[str, datetime] | None:
    contact = next((item for item in get_contacts() if item.id == contact_id), None)
    if contact is None or not contact.enabled:
        return None
    token = secrets.token_urlsafe(24)
    expires_at = datetime.now(timezone.utc) + _CONTACT_LINK_LIFETIME
    hashed_token = token_hash(token)
    client = _client()
    if client is None:
        _demo_contact_invites[hashed_token] = (contact_id, expires_at)
    else:
        result = client.table("contact_link_tokens").insert(
            {
                "token_hash": hashed_token,
                "contact_id": str(contact_id),
                "expires_at": expires_at.isoformat(),
            }
        ).select("token_hash").execute()
        if not result.data:
            raise RuntimeError("Contact Telegram invite was not saved to Supabase")
    return token, expires_at


def link_contact_telegram(token: str, chat_id: str) -> bool:
    hashed_token = token_hash(token)
    now = datetime.now(timezone.utc)
    client = _client()
    if client is None:
        invite = _demo_contact_invites.pop(hashed_token, None)
        if invite is None or invite[1] <= now:
            return False
        for index, contact in enumerate(_demo_contacts):
            if contact.id == invite[0]:
                _demo_contacts[index] = contact.model_copy(
                    update={"telegram_chat_id": chat_id}
                )
                return True
        return False

    invite_result = (
        client.table("contact_link_tokens")
        .select("contact_id")
        .eq("token_hash", hashed_token)
        .gt("expires_at", now.isoformat())
        .limit(1)
        .execute()
    )
    if not invite_result.data:
        return False
    contact_id = str(invite_result.data[0]["contact_id"])
    update_result = (
        client.table("contacts")
        .update({"telegram_chat_id": chat_id})
        .eq("id", contact_id)
        .select("id")
        .execute()
    )
    if not update_result.data:
        raise RuntimeError("Contact Telegram link was not saved to Supabase")
    client.table("contact_link_tokens").delete().eq("token_hash", hashed_token).execute()
    return True


def mark_responding_from_telegram(incident_id: UUID, chat_id: str) -> bool:
    contact = next(
        (
            item
            for item in get_contacts()
            if item.enabled and item.telegram_chat_id == chat_id
        ),
        None,
    )
    if contact is None:
        return False
    client = _client()
    if client is None:
        record = _demo_incidents.get(incident_id)
        has_link = any(
            link[0] == incident_id and link[1] == contact.id and link[2] > datetime.now(timezone.utc)
            for link in _demo_incident_links.values()
        )
        if record is None or record.status != "delivered" or not has_link:
            return False
        _demo_incidents[incident_id] = record.model_copy(
            update={"status": "responding"}
        )
        return True

    link_result = (
        client.table("incident_contact_links")
        .select("token_hash")
        .eq("incident_id", str(incident_id))
        .eq("contact_id", str(contact.id))
        .gt("expires_at", datetime.now(timezone.utc).isoformat())
        .limit(1)
        .execute()
    )
    if not link_result.data:
        return False
    update_result = (
        client.table("incidents")
        .update({"status": "responding"})
        .eq("id", str(incident_id))
        .eq("status", "delivered")
        .select("id")
        .execute()
    )
    return bool(update_result.data)
