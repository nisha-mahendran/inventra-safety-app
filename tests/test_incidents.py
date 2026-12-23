import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main
from app.config import Settings
from app.schemas import IncidentRequest, IncidentRecord, RiskAssessment
from app.services import db_service, gemini_service, logic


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
    create_incident = db_service.create_queued_incident
    created_incident_ids = []
    observed: dict[str, bool] = {}

    def track_incident_creation(incident: IncidentRequest):
        receipt = create_incident(incident)
        created_incident_ids.append(receipt.incident_id)
        return receipt

    def fake_assess_risk(
        incident: IncidentRequest,
    ) -> tuple[RiskAssessment, str]:
        observed["queued_first"] = len(created_incident_ids) == 1 and (
            db_service.get_incident(created_incident_ids[0]) is not None
        )
        return (
            RiskAssessment(
                risk_level="low",
                reasons=["No immediate risk signal was supplied."],
                next_action="Continue the normal check-in plan.",
            ),
            "fallback",
        )

    monkeypatch.setattr(db_service, "create_queued_incident", track_incident_creation)
    monkeypatch.setattr(logic, "assess_risk", fake_assess_risk)

    response = TestClient(main.app).post(
        "/api/incidents",
        json=_sample_incident().model_dump(mode="json"),
    )

    assert response.status_code == 200
    assert response.json()["alert"]["status"] == "queued"
    assert response.json()["risk_assessment_source"] == "fallback"
    assert observed["queued_first"]


def test_demo_incident_can_be_created_and_retrieved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )

    receipt = db_service.create_queued_incident(_sample_incident())
    assessment = RiskAssessment(
        risk_level="high",
        reasons=["An SOS press was recorded."],
        next_action="Contact the user directly.",
    )
    db_service.save_risk_assessment(receipt.incident_id, assessment)
    record = db_service.get_incident(receipt.incident_id)

    assert record is not None
    assert len(record.events) == 3
    assert record.risk_assessment == assessment


def test_supabase_incident_and_events_are_persisted_and_retrieved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tables: dict[str, dict[str, object]] = {
        "incidents": {},
        "events": {},
    }

    class Query:
        def __init__(self, table: str) -> None:
            self.table = table
            self.operation = ""
            self.payload: object = None
            self.incident_id: str | None = None
            self.selected_columns: str | None = None

        def insert(self, payload: object) -> "Query":
            self.operation = "insert"
            self.payload = payload
            return self

        def update(self, payload: object) -> "Query":
            self.operation = "update"
            self.payload = payload
            return self

        def select(self, columns: str) -> "Query":
            if not self.operation:
                self.operation = "select"
            self.selected_columns = columns
            return self

        def eq(self, _: str, value: str) -> "Query":
            self.incident_id = value
            return self

        def limit(self, _: int) -> "Query":
            return self

        def order(self, _: str) -> "Query":
            return self

        def execute(self) -> SimpleNamespace:
            table_rows = tables[self.table]
            if self.operation == "insert":
                rows = self.payload if isinstance(self.payload, list) else [self.payload]
                for row in rows:
                    assert isinstance(row, dict)
                    table_rows[str(row["id"])] = row
                return SimpleNamespace(data=rows)
            if self.operation == "update":
                assert isinstance(self.payload, dict)
                row = table_rows[self.incident_id]
                assert isinstance(row, dict)
                row.update(self.payload)
                return SimpleNamespace(data=[row])
            if self.table == "incidents":
                row = table_rows.get(self.incident_id)
                return SimpleNamespace(data=[row] if row is not None else [])
            rows = [
                row
                for row in table_rows.values()
                if isinstance(row, dict) and row["incident_id"] == self.incident_id
            ]
            if self.selected_columns:
                columns = self.selected_columns.split(",")
                rows = [
                    {column: row[column] for column in columns}
                    for row in rows
                ]
            return SimpleNamespace(data=rows)

    class FakeClient:
        def table(self, name: str) -> Query:
            return Query(name)

    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(
            supabase_url="https://example.supabase.co",
            supabase_service_role_key="test-key",
        ),
    )
    monkeypatch.setattr(db_service, "create_client", lambda *_: FakeClient())

    receipt = db_service.create_queued_incident(_sample_incident())
    assessment = RiskAssessment(
        risk_level="high",
        reasons=["An SOS press was recorded."],
        next_action="Contact the user directly.",
    )
    db_service.save_risk_assessment(receipt.incident_id, assessment)
    record = db_service.get_incident(receipt.incident_id)

    assert record is not None
    assert len(record.events) == 3
    assert record.risk_assessment == assessment


def test_incident_read_endpoint_returns_demo_records_and_404s() -> None:
    sample_id = "574906f2-bca3-465f-ad0a-c74cf60d48cb"
    client = TestClient(main.app)

    response = client.get(f"/api/incidents/{sample_id}")
    missing = client.get("/api/incidents/574906f2-bca3-465f-ad0a-c74cf60d48cc")

    assert response.status_code == 200
    assert len(IncidentRecord.model_validate(response.json()).events) == 3
    assert missing.status_code == 404


def test_supabase_credentials_must_be_configured_together() -> None:
    with pytest.raises(ValidationError):
        Settings(
            supabase_url="https://example.supabase.co",
            supabase_service_role_key=None,
        )

    settings = Settings(supabase_url="", supabase_service_role_key="")
    assert settings.supabase_url is None
    assert settings.supabase_service_role_key is None
