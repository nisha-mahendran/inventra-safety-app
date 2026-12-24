import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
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
    db_service.set_incident_status(receipt.incident_id, "delivered")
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
    assert db_service.get_incident(receipt.incident_id).status == "responding"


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
    monkeypatch.setattr(db_service, "get_first_enabled_contact", lambda: contact)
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
    assert db_service.get_incident(receipt.incident_id).status == "delivered"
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
    monkeypatch.setattr(db_service, "get_first_enabled_contact", lambda: contact)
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
    assert db_service.get_incident(receipt.incident_id).status == "delivered"
    assert db_service.get_incident(future_receipt.incident_id).status == "queued"
    assert db_service.get_incident(cancelled_receipt.incident_id).status == "cancelled"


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


def test_unlinked_first_contact_does_not_skip_to_later_contact(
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
    receipt = db_service.create_queued_incident(_sample_incident())
    record = db_service.get_incident(receipt.incident_id)
    db_service._demo_incidents[receipt.incident_id] = record.model_copy(
        update={"cancel_deadline": record.created_at}
    )

    async def unexpected_send(*_: str) -> None:
        pytest.fail("A later contact must not be notified in the one-contact flow")

    monkeypatch.setattr(logic, "send_alert", unexpected_send)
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

    assert db_service.get_incident(receipt.incident_id).status == "failed"


def test_supabase_credentials_must_be_configured_together() -> None:
    with pytest.raises(ValidationError):
        Settings(
            supabase_url="https://example.supabase.co",
            supabase_service_role_key=None,
        )

    settings = Settings(supabase_url="", supabase_service_role_key="")
    assert settings.supabase_url is None
    assert settings.supabase_service_role_key is None
