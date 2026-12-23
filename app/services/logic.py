from datetime import datetime, timezone
from uuid import UUID, uuid4

from app.schemas import AlertReceipt, IncidentRequest, IncidentResponse
from app.services.gemini_service import assess_risk


_queued_incidents: dict[UUID, IncidentRequest] = {}


def process_incident(incident: IncidentRequest) -> IncidentResponse:
    alert = _queue_alert(incident)
    assessment, source = assess_risk(incident)
    return IncidentResponse(
        alert=alert,
        risk_assessment=assessment,
        risk_assessment_source=source,
    )


def _queue_alert(incident: IncidentRequest) -> AlertReceipt:
    receipt = AlertReceipt(
        incident_id=uuid4(),
        status="queued",
        queued_at=datetime.now(timezone.utc),
    )
    _queued_incidents[receipt.incident_id] = incident
    return receipt
