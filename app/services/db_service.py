import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
from postgrest.exceptions import APIError
from supabase import Client, create_client
from storage3.exceptions import StorageException

from app.config import get_settings
from app.schemas import (
    AlertReceipt,
    CheckInTimerRecord,
    ContactAttemptRecord,
    ContactRecord,
    EvidenceReceipt,
    EvidenceVerification,
    IncidentEvent,
    IncidentRecord,
    IncidentRequest,
    LocationSnapshot,
    RiskAssessment,
    TimerEvent,
)
from app.services.access_service import token_hash


_CANCEL_WINDOW = timedelta(seconds=5)
_CONTACT_LINK_LIFETIME = timedelta(minutes=15)
_SAMPLE_DATA_PATH = Path(__file__).resolve().parents[2] / "data" / "sample.json"
_EVIDENCE_BUCKET = "incident-evidence"
_EVIDENCE_EXTENSIONS = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "m4a",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
}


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
_demo_check_in_timer: dict[str, Any] = {
    "status": "idle",
    "deadline": None,
    "last_heartbeat_at": None,
    "duration_minutes": None,
    "generation": None,
    "incident_id": None,
    "events": [],
}
_demo_evidence: dict[tuple[UUID, UUID], tuple[EvidenceReceipt, bytes]] = {}
_demo_state_lock = Lock()


class EvidenceConflictError(Exception):
    pass


class EvidenceNotReadyError(Exception):
    pass


class EvidenceStorageError(Exception):
    pass


def _client() -> Client | None:
    settings = get_settings()
    if settings.supabase_url is None or settings.supabase_service_role_key is None:
        return None
    return create_client(settings.supabase_url, settings.supabase_service_role_key)


def _evidence_receipt(row: dict[str, Any]) -> EvidenceReceipt:
    return EvidenceReceipt(
        incident_id=UUID(str(row["incident_id"])),
        recording_id=UUID(str(row["recording_id"])),
        fingerprint=row["fingerprint"],
        status=row["status"],
        content_type=row["content_type"],
        byte_size=row["byte_size"],
        uploaded_at=row["uploaded_at"],
    )


def store_incident_evidence(
    incident_id: UUID,
    contents: bytes,
    fingerprint: str,
    content_type: str,
    recording_id: UUID | None = None,
) -> EvidenceReceipt:
    client = _client()
    now = datetime.now(timezone.utc)
    recording_id = recording_id or uuid5(
        NAMESPACE_URL, f"{incident_id}:{fingerprint}"
    )
    extension = _EVIDENCE_EXTENSIONS[content_type]
    storage_path = f"{incident_id}/{recording_id}.{extension}"

    if client is None:
        evidence_key = (incident_id, recording_id)
        with _demo_state_lock:
            existing = _demo_evidence.get(evidence_key)
            if existing is not None:
                receipt, _ = existing
                if not hmac.compare_digest(receipt.fingerprint, fingerprint):
                    raise EvidenceConflictError(
                        "Evidence already exists for this incident"
                    )
                return receipt.model_copy(deep=True)
            receipt = EvidenceReceipt(
                incident_id=incident_id,
                recording_id=recording_id,
                fingerprint=fingerprint,
                status="saved",
                content_type=content_type,
                byte_size=len(contents),
                uploaded_at=now,
            )
            _demo_evidence[evidence_key] = (receipt, contents)
            return receipt.model_copy(deep=True)

    try:
        evidence_query = (
            client.table("incident_evidence")
            .select(
                "incident_id,recording_id,fingerprint,content_type,byte_size,"
                "status,uploaded_at"
            )
            .eq("incident_id", str(incident_id))
            .eq("recording_id", str(recording_id))
            .limit(1)
            .execute()
        )
        evidence_rows: list[dict[str, Any]] = evidence_query.data
        if not evidence_rows:
            client.table("incident_evidence").upsert(
                {
                    "incident_id": str(incident_id),
                    "recording_id": str(recording_id),
                    "fingerprint": fingerprint,
                    "content_type": content_type,
                    "byte_size": len(contents),
                    "storage_path": storage_path,
                    "status": "pending",
                    "uploaded_at": None,
                },
                on_conflict="recording_id",
                ignore_duplicates=True,
            ).execute()
            evidence_query = (
                client.table("incident_evidence")
                .select(
                    "incident_id,recording_id,fingerprint,content_type,"
                    "byte_size,status,uploaded_at,storage_path"
                )
                .eq("incident_id", str(incident_id))
                .eq("recording_id", str(recording_id))
                .limit(1)
                .execute()
            )
            evidence_rows = evidence_query.data
        if not evidence_rows:
            raise EvidenceStorageError("Evidence upload could not be reserved")

        row = evidence_rows[0]
        if (
            not hmac.compare_digest(row["fingerprint"], fingerprint)
            or row["content_type"] != content_type
            or row["byte_size"] != len(contents)
        ):
            raise EvidenceConflictError("Evidence already exists for this incident")
        if row["status"] == "saved":
            return _evidence_receipt(row)

        client.storage.from_(_EVIDENCE_BUCKET).upload(
            path=storage_path,
            file=contents,
            file_options={"content-type": content_type, "upsert": "true"},
        )
        upload_time = datetime.now(timezone.utc)
        saved_query = (
            client.table("incident_evidence")
            .update({"status": "saved", "uploaded_at": upload_time.isoformat()})
            .eq("incident_id", str(incident_id))
            .eq("recording_id", str(recording_id))
            .eq("fingerprint", fingerprint)
            .select(
                "incident_id,recording_id,fingerprint,content_type,byte_size,"
                "status,uploaded_at"
            )
            .execute()
        )
        saved_rows: list[dict[str, Any]] = saved_query.data
        if not saved_rows:
            raise EvidenceStorageError("Evidence upload was not recorded")
        return _evidence_receipt(saved_rows[0])
    except (APIError, StorageException, httpx.HTTPError) as error:
        raise EvidenceStorageError("Evidence storage is unavailable") from error


def verify_incident_evidence(
    incident_id: UUID,
    recording_id: UUID | None = None,
) -> EvidenceVerification | None:
    client = _client()
    if client is None:
        with _demo_state_lock:
            if recording_id is None:
                evidence = next(
                    (
                        entry
                        for (saved_incident_id, _), entry
                        in reversed(list(_demo_evidence.items()))
                        if saved_incident_id == incident_id
                    ),
                    None,
                )
            else:
                evidence = _demo_evidence.get((incident_id, recording_id))
            if evidence is None:
                return None
            receipt, contents = evidence
    else:
        try:
            result = (
                client.table("incident_evidence")
                .select(
                    "incident_id,fingerprint,content_type,byte_size,status,"
                    "recording_id,uploaded_at,storage_path"
                )
                .eq("incident_id", str(incident_id))
            )
            if recording_id is not None:
                result = result.eq("recording_id", str(recording_id))
            else:
                result = result.eq("status", "saved").order(
                    "uploaded_at", desc=True
                )
            result = result.limit(1).execute()
            rows: list[dict[str, Any]] = result.data
            if not rows:
                return None
            row = rows[0]
            if row["status"] != "saved":
                raise EvidenceNotReadyError("Evidence upload is not complete")
            receipt = _evidence_receipt(row)
            contents = client.storage.from_(_EVIDENCE_BUCKET).download(
                row["storage_path"]
            )
        except (APIError, StorageException, httpx.HTTPError) as error:
            raise EvidenceStorageError("Evidence storage is unavailable") from error

    actual_fingerprint = hashlib.sha256(contents).hexdigest()
    return EvidenceVerification(
        incident_id=incident_id,
        recording_id=receipt.recording_id,
        fingerprint=receipt.fingerprint,
        result=(
            "unchanged"
            if hmac.compare_digest(receipt.fingerprint, actual_fingerprint)
            else "altered"
        ),
    )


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


def create_queued_incident(
    incident: IncidentRequest,
    *,
    cancel_window: timedelta = _CANCEL_WINDOW,
    timer_reachability: Literal["reachable", "unreachable"] | None = None,
    created_at: datetime | None = None,
) -> AlertReceipt:
    incident_id = uuid4()
    created_at = created_at or datetime.now(timezone.utc)
    cancel_deadline = created_at + cancel_window
    events = _events_for_incident(incident)
    if timer_reachability is not None:
        for index, event in enumerate(events):
            if (
                event.event_type == "timer"
                and event.data.get("event") == "missed"
            ):
                events[index] = event.model_copy(
                    update={
                        "data": {
                            **event.data,
                            "reachability": timer_reachability,
                        }
                    }
                )
                break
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


def _check_in_timer_record(data: dict[str, Any]) -> CheckInTimerRecord:
    return CheckInTimerRecord(
        status=data["status"],
        deadline=data.get("deadline"),
        last_heartbeat_at=data.get("last_heartbeat_at"),
        duration_minutes=data.get("duration_minutes"),
        incident_id=data.get("incident_id"),
    )


def get_check_in_timer() -> CheckInTimerRecord:
    client = _client()
    if client is None:
        with _demo_state_lock:
            return _check_in_timer_record(_demo_check_in_timer)

    result = (
        client.table("check_in_timers")
        .select("status,deadline,last_heartbeat_at,duration_minutes,incident_id")
        .eq("id", "1")
        .limit(1)
        .execute()
    )
    if not result.data:
        raise RuntimeError("Check-in timer storage is not initialized")
    return _check_in_timer_record(result.data[0])


def start_check_in_timer(duration_minutes: int) -> CheckInTimerRecord | None:
    now = datetime.now(timezone.utc)
    client = _client()
    if client is None:
        with _demo_state_lock:
            if _demo_check_in_timer["status"] == "active":
                return None
            _demo_check_in_timer.update(
                {
                    "status": "active",
                    "deadline": now + timedelta(minutes=duration_minutes),
                    "last_heartbeat_at": now,
                    "duration_minutes": duration_minutes,
                    "generation": uuid4(),
                    "incident_id": None,
                    "events": [
                        TimerEvent(event="started", occurred_at=now).model_dump()
                    ],
                }
            )
            return _check_in_timer_record(_demo_check_in_timer)

    result = client.rpc(
        "start_check_in_timer",
        {"p_duration_minutes": duration_minutes, "p_now": now.isoformat()},
    ).execute()
    if not result.data:
        return None
    return _check_in_timer_record(result.data[0])


def confirm_check_in_timer() -> CheckInTimerRecord | None:
    now = datetime.now(timezone.utc)
    client = _client()
    if client is None:
        with _demo_state_lock:
            if (
                _demo_check_in_timer["status"] != "active"
                or _demo_check_in_timer["deadline"] <= now
            ):
                return None
            duration_minutes = _demo_check_in_timer["duration_minutes"]
            _demo_check_in_timer["deadline"] = now + timedelta(
                minutes=duration_minutes
            )
            _demo_check_in_timer["last_heartbeat_at"] = now
            _demo_check_in_timer["events"].append(
                TimerEvent(event="check_in", occurred_at=now).model_dump()
            )
            return _check_in_timer_record(_demo_check_in_timer)

    result = client.rpc(
        "confirm_check_in_timer", {"p_now": now.isoformat()}
    ).execute()
    if not result.data:
        return None
    return _check_in_timer_record(result.data[0])


def cancel_check_in_timer() -> bool:
    now = datetime.now(timezone.utc)
    client = _client()
    if client is None:
        with _demo_state_lock:
            if (
                _demo_check_in_timer["status"] != "active"
                or _demo_check_in_timer["deadline"] <= now
            ):
                return False
            _demo_check_in_timer["status"] = "idle"
            _demo_check_in_timer["deadline"] = None
            _demo_check_in_timer["events"].append(
                TimerEvent(event="cancelled", occurred_at=now).model_dump()
            )
            return True

    result = client.rpc(
        "cancel_check_in_timer", {"p_now": now.isoformat()}
    ).execute()
    return bool(result.data)


def record_check_in_heartbeat() -> bool:
    now = datetime.now(timezone.utc)
    client = _client()
    if client is None:
        with _demo_state_lock:
            if (
                _demo_check_in_timer["status"] != "active"
                or _demo_check_in_timer["deadline"] <= now
            ):
                return False
            _demo_check_in_timer["last_heartbeat_at"] = now
            return True

    result = (
        client.table("check_in_timers")
        .update({"last_heartbeat_at": now.isoformat()})
        .eq("id", "1")
        .eq("status", "active")
        .gt("deadline", now.isoformat())
        .select("id")
        .execute()
    )
    return bool(result.data)


def expire_due_check_in_timer(
    now: datetime, unreachable_after_seconds: int
) -> list[UUID]:
    client = _client()
    if client is None:
        with _demo_state_lock:
            timer = _demo_check_in_timer
            if (
                timer["status"] != "active"
                or timer["deadline"] > now
            ):
                return []
            last_heartbeat = timer["last_heartbeat_at"]
            reachability: Literal["reachable", "unreachable"] = (
                "unreachable"
                if last_heartbeat
                <= now - timedelta(seconds=unreachable_after_seconds)
                else "reachable"
            )
            timer_events = [
                TimerEvent.model_validate(event)
                for event in timer["events"]
                if event["event"] in {"started", "check_in"}
            ]
            timer_events.extend(
                [
                    TimerEvent(event="missed", occurred_at=now),
                    TimerEvent(event="expired", occurred_at=now),
                ]
            )
            locations = [
                (event.occurred_at, event.data)
                for record in _demo_incidents.values()
                for event in record.events
                if event.event_type == "location"
            ]
            latest_location = max(locations, default=None, key=lambda item: item[0])
            location = (
                LocationSnapshot(
                    latitude=float(latest_location[1]["latitude"]),
                    longitude=float(latest_location[1]["longitude"]),
                    captured_at=latest_location[0],
                )
                if latest_location is not None
                else None
            )
            receipt = create_queued_incident(
                IncidentRequest(
                    timer_events=timer_events[-50:],
                    location=location,
                ),
                cancel_window=timedelta(0),
                timer_reachability=reachability,
                created_at=now,
            )
            timer["status"] = "expired"
            timer["incident_id"] = receipt.incident_id
            return [receipt.incident_id]

    result = client.rpc(
        "process_due_check_in_timer",
        {
            "p_now": now.isoformat(),
            "p_unreachable_after_seconds": unreachable_after_seconds,
        },
    ).execute()
    return [UUID(str(row["incident_id"])) for row in result.data]


def add_incident_location(
    incident_id: UUID, location: LocationSnapshot
) -> bool:
    record = get_incident(incident_id)
    if record is None or record.status not in {
        "queued",
        "sending",
        "accepted",
        "responding",
        "no_response",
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
            "accepted",
            "responding",
            "no_response",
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
            ",closed_by,closed_at"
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
    attempt_result = (
        client.table("incident_contact_attempts")
        .select(
            "attempt_number,round_number,contact_id,contact_name,status,"
            "attempted_at,accepted_at,responded_at,response_deadline"
        )
        .eq("incident_id", str(incident_id))
        .order("attempt_number")
        .execute()
    )
    risk_data = row["risk_assessment"]
    return IncidentRecord(
        incident_id=UUID(str(row["id"])),
        created_at=row["created_at"],
        status=row["status"],
        events=[IncidentEvent.model_validate(event) for event in event_result.data],
        contact_attempts=[
            ContactAttemptRecord.model_validate(attempt)
            for attempt in attempt_result.data
        ],
        risk_assessment=(
            RiskAssessment.model_validate(risk_data) if risk_data is not None else None
        ),
        risk_assessment_source=row["risk_assessment_source"],
        cancel_deadline=row["cancel_deadline"],
        closed_by=row.get("closed_by"),
        closed_at=row.get("closed_at"),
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


def get_linked_enabled_contacts() -> list[ContactRecord]:
    return sorted(
        (
            contact
            for contact in get_contacts()
            if contact.enabled and contact.telegram_chat_id is not None
        ),
        key=lambda contact: contact.priority,
    )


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
        with _demo_state_lock:
            record = _demo_incidents.get(incident_id)
            if (
                record is None
                or record.status != "queued"
                or record.cancel_deadline is None
                or record.cancel_deadline > now
            ):
                return False
            _demo_incidents[incident_id] = record.model_copy(
                update={"status": "sending"}
            )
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
                if (
                    record.status == "queued"
                    and record.cancel_deadline is not None
                    and record.cancel_deadline <= now
                )
                or (
                    record.status in {"accepted", "no_response"}
                    and bool(record.contact_attempts)
                    and record.contact_attempts[-1].status == "accepted"
                    and record.contact_attempts[-1].response_deadline is not None
                    and record.contact_attempts[-1].response_deadline <= now
                )
            ),
            key=lambda record: record.cancel_deadline or record.created_at,
        )
        return [record.incident_id for record in due_records[:limit]]

    queued_result = (
        client.table("incidents")
        .select("id")
        .eq("status", "queued")
        .lte("cancel_deadline", now.isoformat())
        .order("cancel_deadline")
        .limit(limit)
        .execute()
    )
    attempts_result = (
        client.table("incident_contact_attempts")
        .select("incident_id")
        .eq("status", "accepted")
        .lte("response_deadline", now.isoformat())
        .order("response_deadline")
        .limit(limit)
        .execute()
    )
    due_ids = [UUID(str(row["id"])) for row in queued_result.data]
    due_ids.extend(UUID(str(row["incident_id"])) for row in attempts_result.data)
    return list(dict.fromkeys(due_ids))[:limit]


def create_contact_attempt(
    incident_id: UUID,
    contact: ContactRecord,
    attempt_number: int,
    round_number: int,
) -> None:
    attempted_at = datetime.now(timezone.utc)
    attempt = ContactAttemptRecord(
        attempt_number=attempt_number,
        round_number=round_number,
        contact_id=contact.id,
        contact_name=contact.display_name,
        status="sending",
        attempted_at=attempted_at,
    )
    client = _client()
    if client is None:
        record = _demo_incidents.get(incident_id)
        if record is None:
            raise RuntimeError("Incident is missing from demo storage")
        if any(
            item.attempt_number == attempt_number
            for item in record.contact_attempts
        ):
            raise RuntimeError("Contact attempt already exists")
        _demo_incidents[incident_id] = record.model_copy(
            update={"contact_attempts": [*record.contact_attempts, attempt]}
        )
        return

    result = (
        client.table("incident_contact_attempts")
        .insert(
            {
                "incident_id": str(incident_id),
                "attempt_number": attempt_number,
                "round_number": round_number,
                "contact_id": str(contact.id),
                "contact_name": contact.display_name,
                "status": "sending",
                "attempted_at": attempted_at.isoformat(),
            }
        )
        .select("attempt_number")
        .execute()
    )
    if not result.data:
        raise RuntimeError("Contact attempt was not saved to Supabase")


def set_contact_attempt_status(
    incident_id: UUID,
    attempt_number: int,
    status: Literal["accepted", "failed"],
    response_deadline: datetime | None = None,
) -> None:
    accepted_at = datetime.now(timezone.utc) if status == "accepted" else None
    client = _client()
    if client is None:
        record = _demo_incidents.get(incident_id)
        if record is None:
            raise RuntimeError("Incident is missing from demo storage")
        attempts = list(record.contact_attempts)
        index = next(
            (
                index
                for index, attempt in enumerate(attempts)
                if attempt.attempt_number == attempt_number
            ),
            None,
        )
        if index is None:
            raise RuntimeError("Contact attempt is missing from demo storage")
        if attempts[index].status == "responding" and status == "accepted":
            attempts[index] = attempts[index].model_copy(
                update={
                    "accepted_at": accepted_at,
                    "response_deadline": response_deadline,
                }
            )
            _demo_incidents[incident_id] = record.model_copy(
                update={"contact_attempts": attempts}
            )
            return
        if attempts[index].status != "sending":
            raise RuntimeError("Contact attempt is no longer sending")
        attempts[index] = attempts[index].model_copy(
            update={
                "status": status,
                "accepted_at": accepted_at,
                "response_deadline": response_deadline,
            }
        )
        _demo_incidents[incident_id] = record.model_copy(
            update={"contact_attempts": attempts}
        )
        return

    result = (
        client.table("incident_contact_attempts")
        .update(
            {
                "status": status,
                "accepted_at": accepted_at.isoformat() if accepted_at else None,
                "response_deadline": (
                    response_deadline.isoformat() if response_deadline else None
                ),
            }
        )
        .eq("incident_id", str(incident_id))
        .eq("attempt_number", str(attempt_number))
        .eq("status", "sending")
        .select("attempt_number")
        .execute()
    )
    if not result.data and status == "accepted":
        record = get_incident(incident_id)
        if record is not None and any(
            attempt.attempt_number == attempt_number
            and attempt.status == "responding"
            for attempt in record.contact_attempts
        ):
            result = (
                client.table("incident_contact_attempts")
                .update(
                    {
                        "accepted_at": (
                            accepted_at.isoformat() if accepted_at else None
                        ),
                        "response_deadline": (
                            response_deadline.isoformat()
                            if response_deadline
                            else None
                        ),
                    }
                )
                .eq("incident_id", str(incident_id))
                .eq("attempt_number", str(attempt_number))
                .eq("status", "responding")
                .select("attempt_number")
                .execute()
            )
    if not result.data:
        record = get_incident(incident_id)
        if (
            status == "accepted"
            and record is not None
            and any(
                attempt.attempt_number == attempt_number
                and attempt.status == "responding"
                for attempt in record.contact_attempts
            )
        ):
            return
        raise RuntimeError("Contact attempt status was not saved to Supabase")


def claim_due_escalation(incident_id: UUID, now: datetime) -> bool:
    client = _client()
    if client is None:
        with _demo_state_lock:
            record = _demo_incidents.get(incident_id)
            if record is None or record.status not in {"accepted", "no_response"}:
                return False
            if not record.contact_attempts:
                return False
            due_attempt = record.contact_attempts[-1]
            if (
                due_attempt.status != "accepted"
                or due_attempt.response_deadline is None
                or due_attempt.response_deadline > now
            ):
                return False
            attempts = [
                attempt.model_copy(update={"status": "no_response"})
                if attempt.attempt_number == due_attempt.attempt_number
                else attempt
                for attempt in record.contact_attempts
            ]
            _demo_incidents[incident_id] = record.model_copy(
                update={"status": "sending", "contact_attempts": attempts}
            )
            return True

    attempt_result = (
        client.table("incident_contact_attempts")
        .select("attempt_number")
        .eq("incident_id", str(incident_id))
        .eq("status", "accepted")
        .lte("response_deadline", now.isoformat())
        .order("response_deadline")
        .limit(1)
        .execute()
    )
    if not attempt_result.data:
        return False
    attempt_number = attempt_result.data[0]["attempt_number"]
    incident_result = (
        client.table("incidents")
        .update({"status": "no_response"})
        .eq("id", str(incident_id))
        .eq("status", "accepted")
        .select("id")
        .execute()
    )
    if not incident_result.data:
        incident = get_incident(incident_id)
        if incident is None or incident.status != "no_response":
            return False

    client.table("incident_contact_attempts").update(
        {"status": "no_response"}
    ).eq("incident_id", str(incident_id)).eq(
        "attempt_number", str(attempt_number)
    ).eq("status", "accepted").execute()
    claim_result = (
        client.table("incidents")
        .update({"status": "sending"})
        .eq("id", str(incident_id))
        .eq("status", "no_response")
        .select("id")
        .execute()
    )
    return bool(claim_result.data)


def set_incident_status(
    incident_id: UUID,
    status: Literal["accepted", "no_response", "failed"],
) -> None:
    client = _client()
    if client is None:
        record = _demo_incidents.get(incident_id)
        if record is None:
            raise RuntimeError("Incident is missing from demo storage")
        if record.status in {"closed", "responding"}:
            return
        if record.status != "sending":
            raise RuntimeError("Incident is no longer being dispatched")
        _demo_incidents[incident_id] = record.model_copy(update={"status": status})
        return

    result = (
        client.table("incidents")
        .update({"status": status})
        .eq("id", str(incident_id))
        .eq("status", "sending")
        .select("id")
        .execute()
    )
    if not result.data:
        record = get_incident(incident_id)
        if record is None or record.status not in {"closed", "responding"}:
            raise RuntimeError("Incident status was not saved to Supabase")


def respond_to_contact(incident_id: UUID, token: str) -> bool:
    access = get_contact_incident(incident_id, token)
    if access is None or access[0].status not in {
        "accepted",
        "no_response",
        "sending",
    }:
        return False
    return _mark_contact_responding(incident_id, access[1])


def _mark_contact_responding(
    incident_id: UUID, contact: ContactRecord
) -> bool:
    incident = get_incident(incident_id)
    if incident is None or incident.status not in {
        "accepted",
        "no_response",
        "sending",
    }:
        return False
    matching_attempts = [
        attempt
        for attempt in incident.contact_attempts
        if attempt.contact_id == contact.id
        and attempt.status in {"sending", "accepted", "no_response"}
    ]
    if not matching_attempts:
        return False

    client = _client()
    if client is None:
        with _demo_state_lock:
            current = _demo_incidents.get(incident_id)
            if current is None or current.status not in {
                "accepted",
                "no_response",
                "sending",
            }:
                return False
            attempts = [
                attempt.model_copy(
                    update={
                        "status": "responding",
                        "responded_at": datetime.now(timezone.utc),
                    }
                )
                if attempt.contact_id == contact.id
                and attempt.status in {"sending", "accepted", "no_response"}
                else attempt
                for attempt in current.contact_attempts
            ]
            _demo_incidents[incident_id] = current.model_copy(
                update={"status": "responding", "contact_attempts": attempts}
            )
            return True

    attempt_updated = False
    for attempt in matching_attempts:
        result = (
            client.table("incident_contact_attempts")
            .update(
                {
                    "status": "responding",
                    "responded_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            .eq("incident_id", str(incident_id))
            .eq("attempt_number", str(attempt.attempt_number))
            .eq("status", attempt.status)
            .select("attempt_number")
            .execute()
        )
        if result.data:
            attempt_updated = True
    if not attempt_updated:
        return False

    for status in ("accepted", "no_response", "sending"):
        result = (
            client.table("incidents")
            .update({"status": "responding"})
            .eq("id", str(incident_id))
            .eq("status", status)
            .select("id")
            .execute()
        )
        if result.data:
            return True
    return False


def close_incident(incident_id: UUID, actor: str) -> bool:
    now = datetime.now(timezone.utc)
    client = _client()
    if client is None:
        with _demo_state_lock:
            record = _demo_incidents.get(incident_id)
            if record is None or record.status in {"closed", "cancelled"}:
                return False
            _demo_incidents[incident_id] = record.model_copy(
                update={"status": "closed", "closed_by": actor, "closed_at": now}
            )
            return True

    result = (
        client.table("incidents")
        .update(
            {
                "status": "closed",
                "closed_by": actor,
                "closed_at": now.isoformat(),
            }
        )
        .eq("id", str(incident_id))
        .neq("status", "closed")
        .neq("status", "cancelled")
        .select("id")
        .execute()
    )
    return bool(result.data)


def close_contact_incident(incident_id: UUID, token: str) -> bool:
    access = get_contact_incident(incident_id, token)
    if access is None:
        return False
    return close_incident(incident_id, f"contact:{access[1].id}")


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
        has_link = any(
            link[0] == incident_id and link[1] == contact.id and link[2] > datetime.now(timezone.utc)
            for link in _demo_incident_links.values()
        )
        if not has_link:
            return False
        return _mark_contact_responding(incident_id, contact)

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
    return _mark_contact_responding(incident_id, contact)
