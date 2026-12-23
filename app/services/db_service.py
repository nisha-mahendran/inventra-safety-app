import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from supabase import Client, create_client

from app.config import get_settings
from app.schemas import (
    AlertReceipt,
    IncidentEvent,
    IncidentRecord,
    IncidentRequest,
    RiskAssessment,
)


_SAMPLE_DATA_PATH = Path(__file__).resolve().parents[2] / "data" / "sample.json"


def _load_sample_incidents() -> dict[UUID, IncidentRecord]:
    sample_data = json.loads(_SAMPLE_DATA_PATH.read_text(encoding="utf-8"))
    return {
        record.incident_id: record
        for record in (
            IncidentRecord.model_validate(item)
            for item in sample_data["incidents"]
        )
    }


_demo_incidents = _load_sample_incidents()


def _client() -> Client | None:
    settings = get_settings()
    if (
        settings.supabase_url is None
        or settings.supabase_service_role_key is None
    ):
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
    events = _events_for_incident(incident)
    client = _client()

    if client is None:
        _demo_incidents[incident_id] = IncidentRecord(
            incident_id=incident_id,
            created_at=created_at,
            status="queued",
            events=events,
        )
    else:
        incident_result = client.table("incidents").insert(
            {
                "id": str(incident_id),
                "created_at": created_at.isoformat(),
                "status": "queued",
            }
        ).select("id").execute()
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


def save_risk_assessment(
    incident_id: UUID, assessment: RiskAssessment
) -> None:
    client = _client()
    if client is None:
        record = _demo_incidents.get(incident_id)
        if record is None:
            raise RuntimeError("Incident is missing from demo storage")
        _demo_incidents[incident_id] = record.model_copy(
            update={"risk_assessment": assessment}
        )
        return

    result = (
        client.table("incidents")
        .update({"risk_assessment": assessment.model_dump(mode="json")})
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
        .select("id,created_at,status,risk_assessment")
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
        events=[
            IncidentEvent.model_validate(event) for event in event_result.data
        ],
        risk_assessment=(
            RiskAssessment.model_validate(risk_data) if risk_data is not None else None
        ),
    )
