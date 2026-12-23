from app.schemas import AlertReceipt, IncidentRequest, IncidentResponse
from app.services import db_service
from app.services.gemini_service import assess_risk


def process_incident(incident: IncidentRequest) -> IncidentResponse:
    alert = db_service.create_queued_incident(incident)
    assessment, source = assess_risk(incident)
    db_service.save_risk_assessment(alert.incident_id, assessment)
    return IncidentResponse(
        alert=alert,
        risk_assessment=assessment,
        risk_assessment_source=source,
    )
