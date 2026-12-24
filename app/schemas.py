from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TimerEvent(StrictModel):
    event: Literal["started", "check_in", "missed", "expired", "cancelled"]
    occurred_at: datetime


class CheckInTimerStart(StrictModel):
    duration_minutes: int = Field(ge=1, le=1440)


class CheckInTimerRecord(StrictModel):
    status: Literal["idle", "active", "expired"]
    deadline: datetime | None = None
    last_heartbeat_at: datetime | None = None
    duration_minutes: int | None = None
    incident_id: UUID | None = None


class LocationSnapshot(StrictModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    captured_at: datetime


class EvidenceReceipt(StrictModel):
    incident_id: UUID
    recording_id: UUID
    fingerprint: str
    status: Literal["saved"]
    content_type: str
    byte_size: int
    uploaded_at: datetime


class EvidenceVerification(StrictModel):
    incident_id: UUID
    recording_id: UUID
    fingerprint: str
    result: Literal["unchanged", "altered"]


class ButtonPress(StrictModel):
    button: Literal["sos", "cancel", "duress", "check_in", "respond"]
    occurred_at: datetime


class IncidentRequest(StrictModel):
    timer_events: list[TimerEvent] = Field(default_factory=list, max_length=50)
    location: LocationSnapshot | None = None
    button_presses: list[ButtonPress] = Field(default_factory=list, max_length=50)


class RiskAssessment(BaseModel):
    risk_level: Literal["low", "medium", "high"]
    reasons: list[str] = Field(min_length=1, max_length=5)
    next_action: str


class AlertReceipt(StrictModel):
    incident_id: UUID
    status: Literal["queued"]
    queued_at: datetime


class IncidentResponse(StrictModel):
    alert: AlertReceipt
    risk_assessment: RiskAssessment | None = None
    risk_assessment_source: Literal["pending", "gemini", "fallback"] = "pending"


class DemoSession(StrictModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime


class ContactRecord(StrictModel):
    id: UUID
    display_name: str
    relationship: str
    priority: int
    telegram_chat_id: str | None = None
    enabled: bool = True


class ContactLink(StrictModel):
    url: str
    expires_at: datetime


class IncidentEvent(StrictModel):
    id: UUID
    event_type: Literal["timer", "location", "button"]
    occurred_at: datetime
    data: dict[str, str | float]


class ContactAttemptRecord(StrictModel):
    attempt_number: int
    round_number: int
    contact_id: UUID
    contact_name: str
    status: Literal[
        "sending",
        "accepted",
        "responding",
        "no_response",
        "failed",
    ]
    attempted_at: datetime
    accepted_at: datetime | None = None
    responded_at: datetime | None = None
    response_deadline: datetime | None = None


class IncidentRecord(StrictModel):
    incident_id: UUID
    created_at: datetime
    status: Literal[
        "queued",
        "cancelled",
        "sending",
        "accepted",
        "responding",
        "no_response",
        "failed",
        "closed",
    ]
    events: list[IncidentEvent]
    contact_attempts: list[ContactAttemptRecord] = Field(default_factory=list)
    risk_assessment: RiskAssessment | None = None
    risk_assessment_source: Literal["gemini", "fallback"] | None = None
    cancel_deadline: datetime | None = None
    closed_by: str | None = None
    closed_at: datetime | None = None
