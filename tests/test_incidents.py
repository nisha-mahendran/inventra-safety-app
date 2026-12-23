import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main
from app.config import Settings
from app.schemas import IncidentRequest, RiskAssessment
from app.services import gemini_service, logic


def _sample_incident() -> IncidentRequest:
    return IncidentRequest.model_validate(
        {
            "timer_events": [
                {"event": "missed", "occurred_at": "2026-12-23T10:00:00Z"}
            ],
            "location": {
                "latitude": 37.7749,
                "longitude": -122.4194,
                "captured_at": "2026-12-23T10:00:00Z",
            },
            "button_presses": [
                {"button": "sos", "occurred_at": "2026-12-23T10:00:00Z"}
            ],
        }
    )


def test_incident_schema_rejects_unpermitted_sensitive_fields() -> None:
    with pytest.raises(ValidationError):
        IncidentRequest.model_validate(
            {
                "button_presses": [],
                "notes": "private details",
                "audio": "recording",
                "name": "private name",
            }
        )

    with pytest.raises(ValidationError):
        IncidentRequest.model_validate(
            {
                "button_presses": [
                    {
                        "button": "sos",
                        "occurred_at": "2026-12-23T10:00:00Z",
                        "phone_number": "555-0100",
                    }
                ]
            }
        )


def test_gemini_uses_structured_schema_and_only_incident_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}
    expected = {
        "risk_level": "high",
        "reasons": ["A missed timer and SOS press were recorded."],
        "next_action": "Contact the user and follow the emergency plan.",
    }

    class FakeInteractions:
        def create(self, **kwargs: object) -> SimpleNamespace:
            captured.update(kwargs)
            return SimpleNamespace(output_text=json.dumps(expected))

    monkeypatch.setattr(
        gemini_service,
        "get_settings",
        lambda: Settings(gemini_api_key="test-key", gemini_model="test-model"),
    )
    monkeypatch.setattr(
        gemini_service.genai,
        "Client",
        lambda **kwargs: SimpleNamespace(interactions=FakeInteractions()),
    )

    assessment, source = gemini_service.assess_risk(_sample_incident())

    assert assessment == RiskAssessment.model_validate(expected)
    assert source == "gemini"
    assert captured["model"] == "test-model"
    response_format = captured["response_format"]
    assert response_format["mime_type"] == "application/json"
    assert response_format["schema"] == RiskAssessment.model_json_schema()
    input_data = json.loads(str(captured["input"]).split("Incident data:\n", 1)[1])
    assert set(input_data) == {"timer_events", "location", "button_presses"}


def test_missing_gemini_key_returns_fixed_instructions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        gemini_service, "get_settings", lambda: Settings(gemini_api_key=None)
    )

    assessment, source = gemini_service.assess_risk(_sample_incident())

    assert source == "fallback"
    assert assessment.risk_level == "medium"
    assert assessment.reasons == [
        "Automated risk assessment is unavailable; the alert remains queued."
    ]
    assert "contact the user directly" in assessment.next_action


def test_incident_is_queued_before_risk_assessment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queued_before_request = set(logic._queued_incidents)
    observed: dict[str, bool] = {}

    def fake_assess_risk(
        incident: IncidentRequest,
    ) -> tuple[RiskAssessment, str]:
        queued_after_request = set(logic._queued_incidents)
        observed["queued_first"] = len(queued_after_request - queued_before_request) == 1
        return (
            RiskAssessment(
                risk_level="low",
                reasons=["No immediate risk signal was supplied."],
                next_action="Continue the normal check-in plan.",
            ),
            "fallback",
        )

    monkeypatch.setattr(logic, "assess_risk", fake_assess_risk)

    response = TestClient(main.app).post(
        "/api/incidents",
        json=_sample_incident().model_dump(mode="json"),
    )

    assert response.status_code == 200
    assert response.json()["alert"]["status"] == "queued"
    assert response.json()["risk_assessment_source"] == "fallback"
    assert observed["queued_first"]
