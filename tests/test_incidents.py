import asyncio
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Lock
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main
from app.config import Settings
from app.schemas import (
    ContactRecord,
    IncidentRequest,
    IncidentRecord,
    LocationSnapshot,
    RiskAssessment,
)
from app.services import db_service, gemini_service, logic
from app.services.telegram_service import TelegramDeliveryError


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
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    monkeypatch.setattr(db_service, "get_contacts", lambda: [])
    incident_id: UUID | None = None
    observed = False

    def fake_assess_risk(
        incident: IncidentRequest,
    ) -> tuple[RiskAssessment, str]:
        nonlocal observed
        assert incident_id is not None
        stored = db_service.get_incident(incident_id)
        observed = stored is not None and stored.status == "failed"
        return (
            RiskAssessment(
                risk_level="low",
                reasons=["No immediate risk signal was supplied."],
                next_action="Continue the normal check-in plan.",
            ),
            "fallback",
        )

    monkeypatch.setattr(logic, "assess_risk", fake_assess_risk)
    client = TestClient(main.app)
    token = client.post("/api/demo/session").json()["access_token"]

    response = client.post(
        "/api/incidents",
        json=_sample_incident().model_dump(mode="json"),
        headers={"Authorization": f"Bearer {token}"},
    )

    incident_id = UUID(response.json()["alert"]["incident_id"])
    assert response.status_code == 200
    assert response.json()["alert"]["status"] == "queued"
    assert response.json()["risk_assessment_source"] == "pending"
    assert db_service.get_incident(incident_id).risk_assessment is None
    record = db_service.get_incident(incident_id)
    db_service._demo_incidents[incident_id] = record.model_copy(
        update={"cancel_deadline": record.created_at}
    )
    asyncio.run(logic.process_due_incidents())

    assert observed
    assert db_service.get_incident(incident_id).risk_assessment is not None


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
    db_service.save_risk_assessment(receipt.incident_id, assessment, "fallback")
    record = db_service.get_incident(receipt.incident_id)

    assert record is not None
    assert len(record.events) == 3
    assert record.risk_assessment == assessment


def test_location_can_be_added_to_an_active_incident_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    receipt = db_service.create_queued_incident(
        IncidentRequest(
            button_presses=[
                {"button": "sos", "occurred_at": "2026-12-23T10:00:00Z"}
            ]
        )
    )
    location = LocationSnapshot(
        latitude=37.7749,
        longitude=-122.4194,
        captured_at="2026-12-23T10:00:01Z",
    )
    client = TestClient(main.app)
    token = client.post("/api/demo/session").json()["access_token"]

    response = client.post(
        f"/api/incidents/{receipt.incident_id}/location",
        json=location.model_dump(mode="json"),
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    record = db_service.get_incident(receipt.incident_id)
    assert record is not None
    location_event = next(event for event in record.events if event.event_type == "location")
    assert location_event.data == {
        "latitude": location.latitude,
        "longitude": location.longitude,
    }
    db_service._demo_incidents[receipt.incident_id] = record.model_copy(
        update={"status": "cancelled"}
    )
    response = client.post(
        f"/api/incidents/{receipt.incident_id}/location",
        json=location.model_dump(mode="json"),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 409


def test_location_update_requires_demo_user() -> None:
    response = TestClient(main.app).post(
        "/api/incidents/574906f2-bca3-465f-ad0a-c74cf60d48cb/location",
        json={
            "latitude": 37.7749,
            "longitude": -122.4194,
            "captured_at": "2026-12-23T10:00:00Z",
        },
    )

    assert response.status_code == 401


def test_supabase_incident_and_events_are_persisted_and_retrieved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tables: dict[str, dict[str, object]] = {
        "incidents": {},
        "events": {},
        "incident_contact_attempts": {},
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
    db_service.save_risk_assessment(receipt.incident_id, assessment, "fallback")
    record = db_service.get_incident(receipt.incident_id)

    assert record is not None
    assert len(record.events) == 3
    assert record.risk_assessment == assessment


def test_incident_read_endpoint_requires_user_role_and_returns_404s() -> None:
    sample_id = "574906f2-bca3-465f-ad0a-c74cf60d48cb"
    client = TestClient(main.app)

    unauthorized = client.get(f"/api/incidents/{sample_id}")
    token = client.post("/api/demo/session").json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    response = client.get(f"/api/incidents/{sample_id}", headers=headers)
    missing = client.get(
        "/api/incidents/574906f2-bca3-465f-ad0a-c74cf60d48cc",
        headers=headers,
    )

    assert unauthorized.status_code == 401
    assert response.status_code == 200
    assert len(IncidentRecord.model_validate(response.json()).events) == 3
    assert missing.status_code == 404


def test_incident_creation_requires_demo_user_session() -> None:
    response = TestClient(main.app).post(
        "/api/incidents",
        json=_sample_incident().model_dump(mode="json"),
    )

    assert response.status_code == 401


def test_contact_link_is_incident_scoped_and_can_respond(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    incident = _sample_incident()
    receipt = db_service.create_queued_incident(incident)
    contact_id = UUID("c8052490-d3db-4b44-85ce-a15050d80c24")
    token, _ = db_service.create_incident_contact_link(receipt.incident_id, contact_id)
    contact = next(item for item in db_service.get_contacts() if item.id == contact_id)
    db_service.create_contact_attempt(receipt.incident_id, contact, 1, 1)
    db_service.set_contact_attempt_status(
        receipt.incident_id,
        1,
        "accepted",
        datetime.now(timezone.utc) + timedelta(seconds=60),
    )
    record = db_service.get_incident(receipt.incident_id)
    db_service._demo_incidents[receipt.incident_id] = record.model_copy(
        update={"status": "sending"}
    )
    db_service.set_incident_status(receipt.incident_id, "accepted")
    client = TestClient(main.app)

    allowed = client.get(
        f"/api/contact/incidents/{receipt.incident_id}",
        params={"token": token},
    )
    wrong_incident = client.get(
        "/api/contact/incidents/574906f2-bca3-465f-ad0a-c74cf60d48cb",
        params={"token": token},
    )
    response = client.post(
        f"/api/contact/incidents/{receipt.incident_id}/respond",
        params={"token": token},
    )

    assert allowed.status_code == 200
    assert wrong_incident.status_code == 404
    assert response.status_code == 200
    record = db_service.get_incident(receipt.incident_id)
    assert record.status == "responding"
    assert record.contact_attempts[0].status == "responding"
    assert record.contact_attempts[0].accepted_at is not None
    assert record.contact_attempts[0].responded_at is not None


def test_user_and_authorized_contact_can_close_incident(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    client = TestClient(main.app)
    receipt = db_service.create_queued_incident(_sample_incident())
    contact_id = UUID("c8052490-d3db-4b44-85ce-a15050d80c24")
    token, _ = db_service.create_incident_contact_link(receipt.incident_id, contact_id)
    user_token = client.post("/api/demo/session").json()["access_token"]

    assert client.post(
        f"/api/contact/incidents/{receipt.incident_id}/close",
        params={"token": "invalid"},
    ).status_code == 404
    assert client.post(
        f"/api/incidents/{receipt.incident_id}/close"
    ).status_code == 401
    closed = client.post(
        f"/api/contact/incidents/{receipt.incident_id}/close",
        params={"token": token},
    )

    assert closed.status_code == 200
    record = db_service.get_incident(receipt.incident_id)
    assert record.status == "closed"
    assert record.closed_by == f"contact:{contact_id}"
    assert record.closed_at is not None
    assert client.post(
        f"/api/incidents/{receipt.incident_id}/close",
        headers={"Authorization": f"Bearer {user_token}"},
    ).status_code == 409


def test_user_closure_stops_location_updates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    client = TestClient(main.app)
    receipt = db_service.create_queued_incident(_sample_incident())
    record = db_service.get_incident(receipt.incident_id)
    db_service._demo_incidents[receipt.incident_id] = record.model_copy(
        update={"cancel_deadline": record.created_at}
    )
    token = client.post("/api/demo/session").json()["access_token"]
    closed = client.post(
        f"/api/incidents/{receipt.incident_id}/close",
        headers={"Authorization": f"Bearer {token}"},
    )
    location = client.post(
        f"/api/incidents/{receipt.incident_id}/location",
        json={
            "latitude": 37.7749,
            "longitude": -122.4194,
            "captured_at": "2026-12-23T10:00:00Z",
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert closed.status_code == 200
    assert db_service.get_incident(receipt.incident_id).closed_by == "user"
    assert location.status_code == 409

    async def unexpected_send(*_: str) -> None:
        pytest.fail("A closed incident must not send another alert")

    monkeypatch.setattr(logic, "send_alert", unexpected_send)
    assert asyncio.run(logic.process_due_incidents()) == 0


def test_cancellation_prevents_alert_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    receipt = db_service.create_queued_incident(_sample_incident())

    assert db_service.cancel_incident(receipt.incident_id)
    assert not db_service.claim_alert_dispatch(receipt.incident_id)
    assert db_service.get_incident(receipt.incident_id).status == "cancelled"


def test_contact_can_link_telegram_chat_with_expiring_invite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(
        main,
        "get_settings",
        lambda: Settings(
            supabase_url=None,
            supabase_service_role_key=None,
            telegram_bot_username="inventra_demo_bot",
            telegram_webhook_secret="webhook-secret",
        ),
    )
    monkeypatch.setattr(db_service, "_demo_contacts", db_service.get_contacts())
    client = TestClient(main.app)
    user_token = client.post("/api/demo/session").json()["access_token"]
    contact_id = "c8052490-d3db-4b44-85ce-a15050d80c24"
    invite_response = client.post(
        f"/api/contacts/{contact_id}/telegram-invite",
        headers={"Authorization": f"Bearer {user_token}"},
    )
    invite_token = invite_response.json()["url"].split("start=", maxsplit=1)[1]
    linked = client.post(
        "/api/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": "webhook-secret"},
        json={"message": {"text": f"/start {invite_token}", "chat": {"id": 9876}}},
    )

    assert invite_response.status_code == 200
    assert invite_response.json()["url"].startswith(
        "https://t.me/inventra_demo_bot?start="
    )
    assert linked.status_code == 200
    assert linked.json() == {"ok": True}
    assert db_service.get_contacts()[0].telegram_chat_id == "9876"


def test_background_dispatch_sends_location_and_contact_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    monkeypatch.setattr(
        logic,
        "get_settings",
        lambda: Settings(
            supabase_url=None,
            supabase_service_role_key=None,
            telegram_bot_token="test-token",
            app_base_url="https://demo.example",
        ),
    )
    contact = ContactRecord(
        id=UUID("c8052490-d3db-4b44-85ce-a15050d80c24"),
        display_name="Maya Patel",
        relationship="Sister",
        priority=1,
        telegram_chat_id="12345",
    )
    monkeypatch.setattr(db_service, "get_linked_enabled_contacts", lambda: [contact])
    monkeypatch.setattr(db_service, "get_contacts", lambda: [contact])
    incident = IncidentRequest(
        button_presses=[
            {"button": "sos", "occurred_at": "2026-12-23T10:00:00Z"}
        ]
    )
    receipt = db_service.create_queued_incident(incident)
    late_location = LocationSnapshot(
        latitude=40.7128,
        longitude=-74.006,
        captured_at="2026-12-23T10:00:01Z",
    )
    assert db_service.add_incident_location(receipt.incident_id, late_location)
    record = db_service.get_incident(receipt.incident_id)
    db_service._demo_incidents[receipt.incident_id] = record.model_copy(
        update={"cancel_deadline": record.created_at}
    )
    sent: dict[str, str] = {}

    async def fake_send_alert(
        bot_token: str, chat_id: str, message: str, incident_id: str
    ) -> None:
        sent.update(
            bot_token=bot_token,
            chat_id=chat_id,
            message=message,
            incident_id=incident_id,
        )

    monkeypatch.setattr(logic, "send_alert", fake_send_alert)
    assessed: dict[str, IncidentRequest] = {}

    def fake_assess_risk(
        incident_to_assess: IncidentRequest,
    ) -> tuple[RiskAssessment, str]:
        assessed["incident"] = incident_to_assess
        return (
            RiskAssessment(
                risk_level="high",
                reasons=["An SOS was recorded."],
                next_action="Contact the user.",
            ),
            "fallback",
        )

    monkeypatch.setattr(logic, "assess_risk", fake_assess_risk)

    asyncio.run(logic.process_due_incidents())

    assert sent["bot_token"] == "test-token"
    assert sent["chat_id"] == "12345"
    assert str(receipt.incident_id) in sent["message"]
    assert "40.7128, -74.006" in sent["message"]
    assert f"https://demo.example/contact/{receipt.incident_id}#token=" in sent["message"]
    assert assessed["incident"].location == late_location
    assert db_service.get_incident(receipt.incident_id).status == "accepted"
    assert db_service.get_incident(receipt.incident_id).risk_assessment is not None

    monkeypatch.setattr(
        main,
        "get_settings",
        lambda: Settings(
            supabase_url=None,
            supabase_service_role_key=None,
            telegram_webhook_secret="webhook-secret",
        ),
    )
    callback = TestClient(main.app).post(
        "/api/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": "webhook-secret"},
        json={
            "callback_query": {
                "data": f"respond:{receipt.incident_id}",
                "message": {"chat": {"id": 12345}},
            }
        },
    )
    assert callback.json() == {"ok": True}
    assert db_service.get_incident(receipt.incident_id).status == "responding"


def test_cancelled_incident_never_calls_telegram_sender(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    receipt = db_service.create_queued_incident(_sample_incident())
    record = db_service.get_incident(receipt.incident_id)
    db_service._demo_incidents[receipt.incident_id] = record.model_copy(
        update={"cancel_deadline": record.created_at, "status": "cancelled"}
    )

    async def unexpected_send(*_: str) -> None:
        pytest.fail("A cancelled incident must not notify a contact")

    monkeypatch.setattr(logic, "send_alert", unexpected_send)
    asyncio.run(logic.process_due_incidents())

    assert db_service.get_incident(receipt.incident_id).status == "cancelled"


def test_due_alert_is_sent_once_from_persisted_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    monkeypatch.setattr(db_service, "_demo_incident_links", {})
    contact = ContactRecord(
        id=UUID("c8052490-d3db-4b44-85ce-a15050d80c24"),
        display_name="Maya Patel",
        relationship="Sister",
        priority=1,
        telegram_chat_id="12345",
    )
    monkeypatch.setattr(db_service, "get_linked_enabled_contacts", lambda: [contact])
    monkeypatch.setattr(
        logic,
        "get_settings",
        lambda: Settings(telegram_bot_token="test-token"),
    )
    receipt = db_service.create_queued_incident(_sample_incident())
    record = db_service.get_incident(receipt.incident_id)
    db_service._demo_incidents[receipt.incident_id] = record.model_copy(
        update={"cancel_deadline": record.created_at}
    )
    sent: list[str] = []

    async def fake_send_alert(
        bot_token: str, chat_id: str, message: str, incident_id: str
    ) -> None:
        sent.append(incident_id)

    monkeypatch.setattr(logic, "send_alert", fake_send_alert)
    monkeypatch.setattr(
        logic,
        "assess_risk",
        lambda _: (
            RiskAssessment(
                risk_level="high",
                reasons=["An SOS press was recorded."],
                next_action="Contact the user.",
            ),
            "fallback",
        ),
    )
    future_receipt = db_service.create_queued_incident(_sample_incident())
    cancelled_receipt = db_service.create_queued_incident(_sample_incident())
    cancelled_record = db_service.get_incident(cancelled_receipt.incident_id)
    db_service._demo_incidents[cancelled_receipt.incident_id] = (
        cancelled_record.model_copy(
            update={
                "cancel_deadline": cancelled_record.created_at,
                "status": "cancelled",
            }
        )
    )

    assert asyncio.run(logic.process_due_incidents()) == 1
    assert asyncio.run(logic.process_due_incidents()) == 0
    assert sent == [str(receipt.incident_id)]
    assert db_service.get_incident(receipt.incident_id).status == "accepted"
    assert db_service.get_incident(future_receipt.incident_id).status == "queued"
    assert db_service.get_incident(cancelled_receipt.incident_id).status == "cancelled"


def test_escalation_advances_once_per_response_window_for_three_rounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    monkeypatch.setattr(db_service, "_demo_incident_links", {})
    contacts = [
        ContactRecord(
            id=UUID("c8052490-d3db-4b44-85ce-a15050d80c24"),
            display_name="First",
            relationship="Sister",
            priority=1,
            telegram_chat_id="111",
        ),
        ContactRecord(
            id=UUID("0af1bf05-0eb0-474d-bba5-c4fa713e8545"),
            display_name="Second",
            relationship="Friend",
            priority=2,
            telegram_chat_id="222",
        ),
    ]
    monkeypatch.setattr(db_service, "get_contacts", lambda: contacts)
    monkeypatch.setattr(
        logic,
        "get_settings",
        lambda: Settings(telegram_bot_token="test-token"),
    )
    sent: list[str] = []

    async def fake_send_alert(
        bot_token: str, chat_id: str, message: str, incident_id: str
    ) -> None:
        sent.append(chat_id)

    monkeypatch.setattr(logic, "send_alert", fake_send_alert)
    monkeypatch.setattr(
        logic,
        "assess_risk",
        lambda _: (
            RiskAssessment(
                risk_level="high",
                reasons=["An SOS press was recorded."],
                next_action="Contact the user.",
            ),
            "fallback",
        ),
    )
    receipt = db_service.create_queued_incident(_sample_incident())
    record = db_service.get_incident(receipt.incident_id)
    db_service._demo_incidents[receipt.incident_id] = record.model_copy(
        update={"cancel_deadline": record.created_at}
    )

    assert asyncio.run(logic.process_due_incidents()) == 1
    first_attempt = db_service.get_incident(receipt.incident_id).contact_attempts[0]
    assert first_attempt.response_deadline - first_attempt.attempted_at >= timedelta(
        seconds=60
    )
    for current_attempt in range(1, 7):
        record = db_service.get_incident(receipt.incident_id)
        attempts = list(record.contact_attempts)
        attempts[-1] = attempts[-1].model_copy(
            update={
                "response_deadline": datetime.now(timezone.utc)
                - timedelta(seconds=1)
            }
        )
        db_service._demo_incidents[receipt.incident_id] = record.model_copy(
            update={"contact_attempts": attempts}
        )

        assert asyncio.run(logic.process_due_incidents()) == 1
        record = db_service.get_incident(receipt.incident_id)
        if current_attempt < 6:
            assert len(record.contact_attempts) == current_attempt + 1
            assert record.status == "accepted"
        else:
            assert record.status == "no_response"

    assert sent == ["111", "222", "111", "222", "111", "222"]
    assert [attempt.round_number for attempt in record.contact_attempts] == [
        1,
        1,
        2,
        2,
        3,
        3,
    ]
    assert all(attempt.status == "no_response" for attempt in record.contact_attempts)
    assert asyncio.run(logic.process_due_incidents()) == 0


def test_response_at_escalation_deadline_prevents_next_contact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    contact = db_service.get_contacts()[0]
    receipt = db_service.create_queued_incident(_sample_incident())
    token, _ = db_service.create_incident_contact_link(receipt.incident_id, contact.id)
    db_service.create_contact_attempt(receipt.incident_id, contact, 1, 1)
    db_service.set_contact_attempt_status(
        receipt.incident_id,
        1,
        "accepted",
        datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    record = db_service.get_incident(receipt.incident_id)
    db_service._demo_incidents[receipt.incident_id] = record.model_copy(
        update={"status": "sending"}
    )
    db_service.set_incident_status(receipt.incident_id, "accepted")

    assert db_service.respond_to_contact(receipt.incident_id, token)
    assert not db_service.claim_due_escalation(
        receipt.incident_id, datetime.now(timezone.utc)
    )
    record = db_service.get_incident(receipt.incident_id)
    assert record.status == "responding"
    assert record.contact_attempts[0].status == "responding"


def test_due_escalation_is_claimed_once_concurrently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    contact = db_service.get_contacts()[0]
    receipt = db_service.create_queued_incident(_sample_incident())
    db_service.create_contact_attempt(receipt.incident_id, contact, 1, 1)
    db_service.set_contact_attempt_status(
        receipt.incident_id,
        1,
        "accepted",
        datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    record = db_service.get_incident(receipt.incident_id)
    db_service._demo_incidents[receipt.incident_id] = record.model_copy(
        update={"status": "sending"}
    )
    db_service.set_incident_status(receipt.incident_id, "accepted")

    with ThreadPoolExecutor(max_workers=8) as executor:
        claims = list(
            executor.map(
                lambda _: db_service.claim_due_escalation(
                    receipt.incident_id, datetime.now(timezone.utc)
                ),
                range(8),
            )
        )

    assert sum(claims) == 1
    record = db_service.get_incident(receipt.incident_id)
    assert record.status == "sending"
    assert record.contact_attempts[0].status == "no_response"


def test_supabase_escalation_claim_is_atomic_across_fresh_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(timezone.utc)
    incident_id = UUID("574906f2-bca3-465f-ad0a-c74cf60d48cb")
    contact_id = UUID("c8052490-d3db-4b44-85ce-a15050d80c24")
    tables: dict[str, list[dict[str, object]]] = {
        "incidents": [
            {
                "id": str(incident_id),
                "created_at": now.isoformat(),
                "status": "accepted",
                "risk_assessment": None,
                "risk_assessment_source": None,
                "cancel_deadline": (now - timedelta(seconds=65)).isoformat(),
                "closed_by": None,
                "closed_at": None,
            }
        ],
        "events": [],
        "incident_contact_attempts": [
            {
                "incident_id": str(incident_id),
                "attempt_number": 1,
                "round_number": 1,
                "contact_id": str(contact_id),
                "contact_name": "First",
                "status": "accepted",
                "attempted_at": (now - timedelta(seconds=61)).isoformat(),
                "accepted_at": (now - timedelta(seconds=61)).isoformat(),
                "responded_at": None,
                "response_deadline": (now - timedelta(seconds=1)).isoformat(),
            }
        ],
    }
    lock = Lock()

    class Query:
        def __init__(self, table: str) -> None:
            self.table = table
            self.operation = ""
            self.payload: dict[str, object] = {}
            self.filters: dict[str, str] = {}
            self.columns = ""

        def select(self, columns: str) -> "Query":
            if not self.operation:
                self.operation = "select"
            self.columns = columns
            return self

        def update(self, payload: dict[str, object]) -> "Query":
            self.operation = "update"
            self.payload = payload
            return self

        def eq(self, column: str, value: str) -> "Query":
            self.filters[column] = value
            return self

        def lte(self, column: str, value: str) -> "Query":
            self.filters[f"{column}__lte"] = value
            return self

        def order(self, _: str) -> "Query":
            return self

        def limit(self, _: int) -> "Query":
            return self

        def execute(self) -> SimpleNamespace:
            with lock:
                rows = tables[self.table]
                matches = []
                for row in rows:
                    if all(
                        str(row[column]) == value
                        for column, value in self.filters.items()
                        if not column.endswith("__lte")
                    ) and all(
                        str(row[column.removesuffix("__lte")]) <= value
                        for column, value in self.filters.items()
                        if column.endswith("__lte")
                    ):
                        matches.append(row)
                if self.operation == "update":
                    for row in matches:
                        row.update(self.payload)
                if self.columns:
                    selected = self.columns.split(",")
                    matches = [
                        {column: row[column] for column in selected}
                        for row in matches
                    ]
                return SimpleNamespace(data=[row.copy() for row in matches])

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

    with ThreadPoolExecutor(max_workers=8) as executor:
        claims = list(
            executor.map(
                lambda _: db_service.claim_due_escalation(incident_id, now),
                range(8),
            )
        )

    assert sum(claims) == 1
    assert tables["incidents"][0]["status"] == "sending"
    assert tables["incident_contact_attempts"][0]["status"] == "no_response"


def test_telegram_failure_is_recorded_separately_from_acceptance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    monkeypatch.setattr(db_service, "_demo_incident_links", {})
    contact = db_service.get_contacts()[0]
    contact = contact.model_copy(update={"telegram_chat_id": "12345"})
    monkeypatch.setattr(db_service, "get_contacts", lambda: [contact])
    monkeypatch.setattr(
        logic,
        "get_settings",
        lambda: Settings(telegram_bot_token="test-token"),
    )

    async def fail_send(*_: str) -> None:
        raise TelegramDeliveryError("Telegram rejected the message")

    monkeypatch.setattr(logic, "send_alert", fail_send)
    monkeypatch.setattr(
        logic,
        "assess_risk",
        lambda _: (
            RiskAssessment(
                risk_level="medium",
                reasons=["Automated advice is unavailable."],
                next_action="Contact the user directly.",
            ),
            "fallback",
        ),
    )
    receipt = db_service.create_queued_incident(_sample_incident())
    record = db_service.get_incident(receipt.incident_id)
    db_service._demo_incidents[receipt.incident_id] = record.model_copy(
        update={"cancel_deadline": record.created_at}
    )

    assert asyncio.run(logic.process_due_incidents()) == 1
    record = db_service.get_incident(receipt.incident_id)
    assert record.status == "failed"
    assert record.contact_attempts[0].status == "failed"


def test_response_during_telegram_acceptance_is_not_overwritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    monkeypatch.setattr(db_service, "_demo_incident_links", {})
    contact = db_service.get_contacts()[0].model_copy(
        update={"telegram_chat_id": "12345"}
    )
    monkeypatch.setattr(db_service, "get_contacts", lambda: [contact])
    monkeypatch.setattr(
        logic,
        "get_settings",
        lambda: Settings(telegram_bot_token="test-token"),
    )
    monkeypatch.setattr(
        logic,
        "assess_risk",
        lambda _: (
            RiskAssessment(
                risk_level="high",
                reasons=["An SOS press was recorded."],
                next_action="Contact the user.",
            ),
            "fallback",
        ),
    )

    async def respond_during_send(
        bot_token: str, chat_id: str, message: str, incident_id: str
    ) -> None:
        assert db_service.mark_responding_from_telegram(
            UUID(incident_id), chat_id
        )

    monkeypatch.setattr(logic, "send_alert", respond_during_send)
    receipt = db_service.create_queued_incident(_sample_incident())
    record = db_service.get_incident(receipt.incident_id)
    db_service._demo_incidents[receipt.incident_id] = record.model_copy(
        update={"cancel_deadline": record.created_at}
    )

    assert asyncio.run(logic.process_due_incidents()) == 1
    record = db_service.get_incident(receipt.incident_id)
    assert record.status == "responding"
    assert record.contact_attempts[0].status == "responding"
    assert record.contact_attempts[0].accepted_at is not None
    assert record.contact_attempts[0].responded_at is not None


def test_supabase_claim_is_atomic_across_fresh_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident_id = UUID("574906f2-bca3-465f-ad0a-c74cf60d48cb")
    row = {
        "id": str(incident_id),
        "status": "queued",
        "cancel_deadline": "2026-12-23T10:00:00+00:00",
    }
    lock = Lock()
    clients_created = 0

    class Query:
        def __init__(self) -> None:
            self.payload: dict[str, str] = {}
            self.filters: dict[str, str] = {}

        def update(self, payload: dict[str, str]) -> "Query":
            self.payload = payload
            return self

        def eq(self, column: str, value: str) -> "Query":
            self.filters[column] = value
            return self

        def lte(self, column: str, value: str) -> "Query":
            self.filters[f"{column}__lte"] = value
            return self

        def select(self, _: str) -> "Query":
            return self

        def execute(self) -> SimpleNamespace:
            with lock:
                deadline = self.filters["cancel_deadline__lte"]
                if (
                    row["id"] == self.filters["id"]
                    and row["status"] == self.filters["status"]
                    and row["cancel_deadline"] <= deadline
                ):
                    row.update(self.payload)
                    return SimpleNamespace(data=[row.copy()])
                return SimpleNamespace(data=[])

    class FakeClient:
        def table(self, _: str) -> Query:
            return Query()

    def create_client(*_: str) -> FakeClient:
        nonlocal clients_created
        clients_created += 1
        return FakeClient()

    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(
            supabase_url="https://example.supabase.co",
            supabase_service_role_key="test-key",
        ),
    )
    monkeypatch.setattr(db_service, "create_client", create_client)

    with ThreadPoolExecutor(max_workers=8) as executor:
        claims = list(
            executor.map(
                lambda _: db_service.claim_alert_dispatch(incident_id), range(8)
            )
        )

    assert sum(claims) == 1
    assert clients_created == 8
    assert row["status"] == "sending"


def test_scheduler_endpoint_authenticates_and_requires_persistence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TestClient(main.app)
    settings = Settings(scheduler_secret="scheduler-secret")
    monkeypatch.setattr(main, "get_settings", lambda: settings)

    assert client.post("/api/scheduler/process").status_code == 403
    assert client.post(
        "/api/scheduler/process",
        headers={"X-Scheduler-Secret": "wrong-secret"},
    ).status_code == 403
    assert client.post(
        "/api/scheduler/process",
        headers={"X-Scheduler-Secret": "scheduler-secret"},
    ).status_code == 503

    monkeypatch.setattr(
        main,
        "get_settings",
        lambda: Settings(
            scheduler_secret="scheduler-secret",
            supabase_url="https://example.supabase.co",
            supabase_service_role_key="test-key",
            access_token_secret="stable-test-secret",
            vercel=True,
        ),
    )

    async def fake_process_due_incidents() -> int:
        return 2

    monkeypatch.setattr(main, "process_due_incidents", fake_process_due_incidents)
    processed = client.post(
        "/api/scheduler/process",
        headers={"X-Scheduler-Secret": "scheduler-secret"},
    )
    assert processed.status_code == 200
    assert processed.json() == {"processed": 2}


@pytest.mark.parametrize(
    "settings",
    [
        Settings(vercel=True),
        Settings(vercel=True, access_token_secret="stable-test-secret"),
    ],
)
def test_deployed_demo_sessions_require_durable_configuration(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    monkeypatch.setattr(main, "get_settings", lambda: settings)

    response = TestClient(main.app).post("/api/demo/session")

    assert response.status_code == 503


def test_dispatch_skips_unlinked_contact_and_uses_first_linked_contact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    contacts = [
        ContactRecord(
            id=UUID("c8052490-d3db-4b44-85ce-a15050d80c24"),
            display_name="First",
            relationship="Sister",
            priority=1,
            telegram_chat_id=None,
        ),
        ContactRecord(
            id=UUID("0af1bf05-0eb0-474d-bba5-c4fa713e8545"),
            display_name="Second",
            relationship="Friend",
            priority=2,
            telegram_chat_id="12345",
        ),
    ]
    monkeypatch.setattr(db_service, "get_contacts", lambda: contacts)
    monkeypatch.setattr(
        logic,
        "get_settings",
        lambda: Settings(telegram_bot_token="test-token"),
    )
    receipt = db_service.create_queued_incident(_sample_incident())
    record = db_service.get_incident(receipt.incident_id)
    db_service._demo_incidents[receipt.incident_id] = record.model_copy(
        update={"cancel_deadline": record.created_at}
    )

    sent: list[str] = []

    async def fake_send_alert(
        bot_token: str, chat_id: str, message: str, incident_id: str
    ) -> None:
        sent.append(chat_id)

    monkeypatch.setattr(logic, "send_alert", fake_send_alert)
    monkeypatch.setattr(
        logic,
        "assess_risk",
        lambda _: (
            RiskAssessment(
                risk_level="medium",
                reasons=["Automated advice is unavailable."],
                next_action="Contact the user directly.",
            ),
            "fallback",
        ),
    )
    asyncio.run(logic.process_due_incidents())

    record = db_service.get_incident(receipt.incident_id)
    assert record.status == "accepted"
    assert sent == ["12345"]
    assert record.contact_attempts[0].contact_name == "Second"


def test_supabase_credentials_must_be_configured_together() -> None:
    with pytest.raises(ValidationError):
        Settings(
            supabase_url="https://example.supabase.co",
            supabase_service_role_key=None,
        )

    settings = Settings(supabase_url="", supabase_service_role_key="")
    assert settings.supabase_url is None
    assert settings.supabase_service_role_key is None


def test_check_in_timer_requires_user_session_and_records_confirmations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(main, "get_settings", lambda: Settings())
    monkeypatch.setattr(
        db_service,
        "_demo_check_in_timer",
        {
            "status": "idle",
            "deadline": None,
            "last_heartbeat_at": None,
            "duration_minutes": None,
            "generation": None,
            "incident_id": None,
            "events": [],
        },
    )
    client = TestClient(main.app)
    assert client.post(
        "/api/check-in-timer", json={"duration_minutes": 15}
    ).status_code == 401

    token = client.post("/api/demo/session").json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    started = client.post(
        "/api/check-in-timer",
        json={"duration_minutes": 15},
        headers=headers,
    )
    assert started.status_code == 200
    assert started.json()["status"] == "active"
    assert client.post(
        "/api/check-in-timer",
        json={"duration_minutes": 10},
        headers=headers,
    ).status_code == 409
    assert db_service.expire_due_check_in_timer(datetime.now(timezone.utc), 60) == []

    confirmed = client.post("/api/check-in-timer/confirm", headers=headers)
    assert confirmed.status_code == 200
    assert confirmed.json()["deadline"] > started.json()["deadline"]
    assert client.post("/api/check-in-timer/heartbeat", headers=headers).json() == {
        "status": "recorded"
    }
    assert [
        event["event"] for event in db_service._demo_check_in_timer["events"]
    ] == ["started", "check_in"]
    db_service._demo_check_in_timer["deadline"] = (
        datetime.now(timezone.utc) - timedelta(seconds=1)
    )
    assert client.post("/api/check-in-timer/confirm", headers=headers).status_code == 409
    assert client.post("/api/check-in-timer/cancel", headers=headers).status_code == 409


@pytest.mark.parametrize(
    ("heartbeat_age", "expected_reachability"),
    [(59, "reachable"), (60, "unreachable"), (61, "unreachable")],
)
def test_check_in_expiry_records_reachability_and_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
    heartbeat_age: int,
    expected_reachability: str,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    monkeypatch.setattr(
        db_service,
        "_demo_check_in_timer",
        {
            "status": "idle",
            "deadline": None,
            "last_heartbeat_at": None,
            "duration_minutes": None,
            "generation": None,
            "incident_id": None,
            "events": [],
        },
    )
    db_service.start_check_in_timer(5)
    now = datetime.now(timezone.utc)
    db_service._demo_check_in_timer["deadline"] = now - timedelta(seconds=1)
    db_service._demo_check_in_timer["last_heartbeat_at"] = now - timedelta(
        seconds=heartbeat_age
    )

    expired = db_service.expire_due_check_in_timer(now, 60)

    assert len(expired) == 1
    record = db_service.get_incident(expired[0])
    assert record is not None
    missed = next(
        event
        for event in record.events
        if event.event_type == "timer" and event.data["event"] == "missed"
    )
    assert missed.data["reachability"] == expected_reachability
    assert any(
        event.event_type == "timer" and event.data["event"] == "expired"
        for event in record.events
    )
    assert not any(event.event_type == "location" for event in record.events)
    assert db_service.expire_due_check_in_timer(now, 60) == []


def test_missed_check_in_alert_includes_last_location_timestamp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(
        db_service,
        "_demo_check_in_timer",
        {
            "status": "idle",
            "deadline": None,
            "last_heartbeat_at": None,
            "duration_minutes": None,
            "generation": None,
            "incident_id": None,
            "events": [],
        },
    )
    monkeypatch.setattr(
        logic,
        "get_settings",
        lambda: Settings(
            telegram_bot_token="test-token",
            app_base_url="https://demo.example",
        ),
    )
    contact = ContactRecord(
        id=UUID("c8052490-d3db-4b44-85ce-a15050d80c24"),
        display_name="Maya Patel",
        relationship="Sister",
        priority=1,
        telegram_chat_id="12345",
    )
    monkeypatch.setattr(db_service, "get_linked_enabled_contacts", lambda: [contact])
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    location = LocationSnapshot(
        latitude=37.7749,
        longitude=-122.4194,
        captured_at="2026-12-24T04:00:00Z",
    )
    db_service.create_queued_incident(IncidentRequest(location=location))
    db_service.start_check_in_timer(1)
    now = datetime.now(timezone.utc)
    db_service._demo_check_in_timer["deadline"] = now - timedelta(seconds=1)
    db_service._demo_check_in_timer["last_heartbeat_at"] = now - timedelta(seconds=61)
    sent_messages: list[str] = []

    async def fake_send_alert(
        bot_token: str, chat_id: str, message: str, incident_id: str
    ) -> None:
        sent_messages.append(message)

    monkeypatch.setattr(logic, "send_alert", fake_send_alert)
    monkeypatch.setattr(
        logic,
        "assess_risk",
        lambda _: (
            RiskAssessment(
                risk_level="high",
                reasons=["A check-in was missed."],
                next_action="Contact the user.",
            ),
            "fallback",
        ),
    )

    processed = asyncio.run(logic.process_due_incidents())

    assert processed == 1
    assert len(sent_messages) == 1
    assert "User status: unreachable" in sent_messages[0]
    assert "Last known location: 37.7749, -122.4194" in sent_messages[0]
    assert "captured at 2026-12-24T04:00:00+00:00" in sent_messages[0]
    assert db_service.get_check_in_timer().status == "expired"


def test_supabase_timer_expiry_uses_scheduler_rpc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident_id = UUID("574906f2-bca3-465f-ad0a-c74cf60d48cd")
    calls: list[tuple[str, dict[str, object]]] = []

    class FakeClient:
        def rpc(
            self, name: str, parameters: dict[str, object]
        ) -> SimpleNamespace:
            calls.append((name, parameters))
            return SimpleNamespace(
                execute=lambda: SimpleNamespace(
                    data=[{"incident_id": str(incident_id)}]
                )
            )

    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(
            supabase_url="https://example.supabase.co",
            supabase_service_role_key="test-key",
        ),
    )
    monkeypatch.setattr(db_service, "create_client", lambda *_: FakeClient())
    now = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)

    result = db_service.expire_due_check_in_timer(now, 60)

    assert result == [incident_id]
    assert calls == [
        (
            "process_due_check_in_timer",
            {
                "p_now": now.isoformat(),
                "p_unreachable_after_seconds": 60,
            },
        )
    ]


def test_evidence_upload_retries_idempotently_and_detects_tampering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(main, "get_settings", lambda: Settings())
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    monkeypatch.setattr(db_service, "_demo_evidence", {})
    incident_id = db_service.create_queued_incident(IncidentRequest()).incident_id
    client = TestClient(main.app)
    token = client.post("/api/demo/session").json()["access_token"]
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "audio/webm",
        "X-Content-SHA256": hashlib.sha256(b"recorded audio").hexdigest(),
        "X-Recording-ID": "654906f2-bca3-465f-ad0a-c74cf60d48cd",
    }

    first = client.post(
        f"/api/incidents/{incident_id}/evidence",
        content=b"recorded audio",
        headers=headers,
    )
    retry = client.post(
        f"/api/incidents/{incident_id}/evidence",
        content=b"recorded audio",
        headers=headers,
    )
    verified = client.post(
        f"/api/incidents/{incident_id}/evidence/verify",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert first.status_code == 200
    assert first.json() == retry.json()
    assert first.json()["status"] == "saved"
    assert verified.json()["result"] == "unchanged"
    first_recording_id = first.json()["recording_id"]
    assert verified.json()["recording_id"] == first_recording_id
    second_headers = {
        **headers,
        "X-Content-SHA256": hashlib.sha256(b"second recording").hexdigest(),
        "X-Recording-ID": "754906f2-bca3-465f-ad0a-c74cf60d48cd",
    }
    second = client.post(
        f"/api/incidents/{incident_id}/evidence",
        content=b"second recording",
        headers=second_headers,
    )
    assert second.status_code == 200
    assert second.json()["recording_id"] != first_recording_id
    assert len(db_service._demo_evidence) == 2
    db_service._demo_evidence[(incident_id, UUID(first_recording_id))] = (
        db_service._demo_evidence[(incident_id, UUID(first_recording_id))][0],
        b"altered audio",
    )
    altered = client.post(
        f"/api/incidents/{incident_id}/evidence/verify"
        f"?recording_id={first_recording_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert altered.status_code == 200
    assert altered.json()["result"] == "altered"
    assert len(db_service._demo_evidence) == 2


def test_evidence_endpoints_reject_unauthorized_and_invalid_uploads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(supabase_url=None, supabase_service_role_key=None),
    )
    monkeypatch.setattr(main, "get_settings", lambda: Settings())
    monkeypatch.setattr(db_service, "_demo_incidents", {})
    monkeypatch.setattr(db_service, "_demo_evidence", {})
    incident_id = db_service.create_queued_incident(IncidentRequest()).incident_id
    client = TestClient(main.app)
    token = client.post("/api/demo/session").json()["access_token"]
    user_headers = {"Authorization": f"Bearer {token}"}

    unauthorized = client.post(
        f"/api/incidents/{incident_id}/evidence",
        content=b"recorded audio",
        headers={
            "Content-Type": "audio/webm",
            "X-Content-SHA256": hashlib.sha256(b"recorded audio").hexdigest(),
        },
    )
    unsupported = client.post(
        f"/api/incidents/{incident_id}/evidence",
        content=b"recorded audio",
        headers={
            **user_headers,
            "Content-Type": "text/plain",
            "X-Content-SHA256": hashlib.sha256(b"recorded audio").hexdigest(),
        },
    )
    mismatched = client.post(
        f"/api/incidents/{incident_id}/evidence",
        content=b"recorded audio",
        headers={
            **user_headers,
            "Content-Type": "audio/webm",
            "X-Content-SHA256": "0" * 64,
        },
    )
    contact_attempt = client.post(
        f"/api/contact/incidents/{incident_id}/evidence?token=contact-token",
        content=b"recorded audio",
    )

    assert unauthorized.status_code == 401
    assert unsupported.status_code == 415
    assert mismatched.status_code == 422
    assert contact_attempt.status_code == 404


def test_supabase_evidence_upload_uses_private_storage_and_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident_id = UUID("574906f2-bca3-465f-ad0a-c74cf60d48cd")
    rows: dict[str, dict[str, object]] = {}
    files: dict[str, bytes] = {}
    uploads: list[str] = []

    class FakeQuery:
        def __init__(self) -> None:
            self.operation = "select"
            self.values: dict[str, object] = {}
            self.filters: dict[str, str] = {}

        def select(self, _: str) -> "FakeQuery":
            return self

        def eq(self, key: str, value: str) -> "FakeQuery":
            self.filters[key] = value
            return self

        def limit(self, _: int) -> "FakeQuery":
            return self

        def order(self, _: str, *, desc: bool = False) -> "FakeQuery":
            return self

        def upsert(
            self,
            values: dict[str, object],
            *,
            on_conflict: str,
            ignore_duplicates: bool,
        ) -> "FakeQuery":
            assert on_conflict == "recording_id"
            assert ignore_duplicates
            self.operation = "upsert"
            self.values = values
            return self

        def update(self, values: dict[str, object]) -> "FakeQuery":
            self.operation = "update"
            self.values = values
            return self

        def execute(self) -> SimpleNamespace:
            key = self.filters.get("recording_id")
            if self.operation == "upsert":
                key = str(self.values["recording_id"])
                rows.setdefault(key, dict(self.values))
                return SimpleNamespace(data=[])
            if key is not None:
                row = rows.get(key)
                matching_rows = [row] if row is not None else []
            else:
                matching_rows = [
                    row for row in rows.values()
                    if row["incident_id"] == self.filters.get("incident_id")
                ]
            if self.operation == "update":
                for row in matching_rows:
                    row.update(self.values)
            return SimpleNamespace(data=matching_rows[:1])

    class FakeBucket:
        def upload(
            self,
            *,
            path: str,
            file: bytes,
            file_options: dict[str, str],
        ) -> None:
            assert file_options["content-type"] == "audio/webm"
            assert file_options["upsert"] == "true"
            uploads.append(path)
            files[path] = file

        def download(self, path: str) -> bytes:
            return files[path]

    class FakeStorage:
        def from_(self, bucket: str) -> FakeBucket:
            assert bucket == "incident-evidence"
            return FakeBucket()

    class FakeClient:
        storage = FakeStorage()

        def table(self, _: str) -> FakeQuery:
            return FakeQuery()

    monkeypatch.setattr(
        db_service,
        "get_settings",
        lambda: Settings(
            supabase_url="https://example.supabase.co",
            supabase_service_role_key="test-key",
        ),
    )
    monkeypatch.setattr(db_service, "create_client", lambda *_: FakeClient())
    contents = b"persisted audio"
    fingerprint = hashlib.sha256(contents).hexdigest()
    recording_id = UUID("654906f2-bca3-465f-ad0a-c74cf60d48cd")

    first = db_service.store_incident_evidence(
        incident_id, contents, fingerprint, "audio/webm", recording_id
    )
    retry = db_service.store_incident_evidence(
        incident_id, contents, fingerprint, "audio/webm", recording_id
    )
    second_contents = b"second persisted audio"
    second_recording = db_service.store_incident_evidence(
        incident_id,
        second_contents,
        hashlib.sha256(second_contents).hexdigest(),
        "audio/webm",
        UUID("754906f2-bca3-465f-ad0a-c74cf60d48cd"),
    )
    verified = db_service.verify_incident_evidence(incident_id, recording_id)

    assert first == retry
    assert first.recording_id == retry.recording_id
    assert first.recording_id != second_recording.recording_id
    assert len(rows) == 2
    assert len(uploads) == 2
    assert verified is not None
    assert verified.recording_id == recording_id
    assert verified.result == "unchanged"
    files[f"{incident_id}/{recording_id}.webm"] = b"altered audio"
    altered = db_service.verify_incident_evidence(incident_id, recording_id)
    assert altered is not None
    assert altered.result == "altered"
