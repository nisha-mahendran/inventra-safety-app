from hmac import compare_digest
from pathlib import Path
from uuid import UUID

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.schemas import (
    ContactLink,
    ContactRecord,
    DemoSession,
    IncidentRecord,
    IncidentRequest,
    IncidentResponse,
    LocationSnapshot,
)
from app.services import db_service
from app.services.access_service import (
    create_demo_user_session,
    is_demo_user_token_valid,
)
from app.services.logic import complete_queued_incident, queue_incident


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI()
app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


@app.get("/", include_in_schema=False)
def read_index() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/contact/{incident_id}", include_in_schema=False)
def read_contact_page(incident_id: UUID) -> FileResponse:
    return FileResponse(FRONTEND_DIR / "contact.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy"}


def _require_demo_user(authorization: str | None) -> None:
    if authorization is None or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="A demo user session is required")
    token = authorization.removeprefix("Bearer ")
    if not is_demo_user_token_valid(token):
        raise HTTPException(status_code=401, detail="The demo user session is invalid")


@app.post("/api/demo/session", response_model=DemoSession)
def create_demo_session() -> DemoSession:
    return create_demo_user_session()


@app.get("/api/contacts", response_model=list[ContactRecord])
def read_contacts(authorization: str | None = Header(default=None)) -> list[ContactRecord]:
    _require_demo_user(authorization)
    return db_service.get_contacts()


@app.post("/api/contacts/{contact_id}/telegram-invite", response_model=ContactLink)
def create_telegram_invite(
    contact_id: UUID, authorization: str | None = Header(default=None)
) -> ContactLink:
    _require_demo_user(authorization)
    settings = get_settings()
    if settings.telegram_bot_username is None:
        raise HTTPException(status_code=503, detail="Telegram bot is not configured")
    invite = db_service.create_contact_invite(contact_id)
    if invite is None:
        raise HTTPException(status_code=404, detail="Contact not found")
    token, expires_at = invite
    return ContactLink(
        url=f"https://t.me/{settings.telegram_bot_username}?start={token}",
        expires_at=expires_at,
    )


@app.post("/api/incidents", response_model=IncidentResponse)
def create_incident(
    incident: IncidentRequest,
    background_tasks: BackgroundTasks,
    authorization: str | None = Header(default=None),
) -> IncidentResponse:
    _require_demo_user(authorization)
    response = queue_incident(incident)
    background_tasks.add_task(
        complete_queued_incident, response.alert.incident_id, incident
    )
    return response


@app.get("/api/incidents/{incident_id}", response_model=IncidentRecord)
def read_incident(
    incident_id: UUID, authorization: str | None = Header(default=None)
) -> IncidentRecord:
    _require_demo_user(authorization)
    record = db_service.get_incident(incident_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    return record


@app.post("/api/incidents/{incident_id}/cancel")
def cancel_incident(
    incident_id: UUID, authorization: str | None = Header(default=None)
) -> dict[str, str]:
    _require_demo_user(authorization)
    if not db_service.cancel_incident(incident_id):
        raise HTTPException(
            status_code=409,
            detail="The alert can no longer be cancelled",
        )
    return {"status": "cancelled"}


@app.post("/api/incidents/{incident_id}/location")
def save_incident_location(
    incident_id: UUID,
    location: LocationSnapshot,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    _require_demo_user(authorization)
    if not db_service.add_incident_location(incident_id, location):
        if db_service.get_incident(incident_id) is None:
            raise HTTPException(status_code=404, detail="Incident not found")
        raise HTTPException(status_code=409, detail="Incident is no longer active")
    return {"status": "saved"}


@app.get("/api/contact/incidents/{incident_id}", response_model=IncidentRecord)
def read_contact_incident(incident_id: UUID, token: str) -> IncidentRecord:
    access = db_service.get_contact_incident(incident_id, token)
    if access is None:
        raise HTTPException(status_code=404, detail="Incident link is invalid or expired")
    return access[0]


@app.post("/api/contact/incidents/{incident_id}/respond")
def contact_respond(incident_id: UUID, token: str) -> dict[str, str]:
    if not db_service.respond_to_contact(incident_id, token):
        if db_service.get_contact_incident(incident_id, token) is None:
            raise HTTPException(
                status_code=404, detail="Incident link is invalid or expired"
            )
        raise HTTPException(status_code=409, detail="Incident is not awaiting a response")
    return {"status": "responding"}


@app.post("/api/telegram/webhook")
def telegram_webhook(
    update: dict[str, object],
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict[str, bool]:
    expected_secret = get_settings().telegram_webhook_secret
    if (
        expected_secret is None
        or x_telegram_bot_api_secret_token is None
        or not compare_digest(x_telegram_bot_api_secret_token, expected_secret)
    ):
        raise HTTPException(status_code=403, detail="Invalid Telegram webhook secret")

    message = update.get("message")
    if isinstance(message, dict):
        text = message.get("text")
        chat = message.get("chat")
        if isinstance(text, str) and isinstance(chat, dict):
            parts = text.split(maxsplit=1)
            if len(parts) == 2 and parts[0].split("@", maxsplit=1)[0] == "/start":
                return {
                    "ok": db_service.link_contact_telegram(
                        parts[1], str(chat.get("id", ""))
                    )
                }

    callback = update.get("callback_query")
    if isinstance(callback, dict):
        data = callback.get("data")
        callback_message = callback.get("message")
        if isinstance(data, str) and data.startswith("respond:") and isinstance(
            callback_message, dict
        ):
            chat = callback_message.get("chat")
            if isinstance(chat, dict):
                try:
                    incident_id = UUID(data.removeprefix("respond:"))
                except ValueError:
                    return {"ok": False}
                return {
                    "ok": db_service.mark_responding_from_telegram(
                        incident_id, str(chat.get("id", ""))
                    )
                }
    return {"ok": True}
