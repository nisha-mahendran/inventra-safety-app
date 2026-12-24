import hashlib
import hmac
import re
from hmac import compare_digest
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.schemas import (
    CheckInTimerRecord,
    CheckInTimerStart,
    ContactLink,
    ContactRecord,
    DemoSession,
    EvidenceReceipt,
    EvidenceVerification,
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
from app.services.logic import process_due_incidents, queue_incident


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
MAX_EVIDENCE_BYTES = 25 * 1024 * 1024
ALLOWED_EVIDENCE_TYPES = {
    "audio/webm",
    "audio/ogg",
    "audio/mp4",
    "audio/mpeg",
    "audio/wav",
}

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


def _require_deployment_configuration() -> None:
    settings = get_settings()
    if settings.vercel and (
        settings.supabase_url is None
        or settings.supabase_service_role_key is None
        or settings.access_token_secret is None
    ):
        raise HTTPException(
            status_code=503,
            detail=(
                "Deployed safety flows require Supabase and ACCESS_TOKEN_SECRET "
                "to be configured"
            ),
        )


def _require_demo_user(authorization: str | None) -> None:
    _require_deployment_configuration()
    if authorization is None or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="A demo user session is required")
    token = authorization.removeprefix("Bearer ")
    if not is_demo_user_token_valid(token):
        raise HTTPException(status_code=401, detail="The demo user session is invalid")


@app.post("/api/demo/session", response_model=DemoSession)
def create_demo_session() -> DemoSession:
    _require_deployment_configuration()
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
    authorization: str | None = Header(default=None),
) -> IncidentResponse:
    _require_demo_user(authorization)
    return queue_incident(incident)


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


@app.post("/api/incidents/{incident_id}/close")
def close_user_incident(
    incident_id: UUID, authorization: str | None = Header(default=None)
) -> dict[str, str]:
    _require_demo_user(authorization)
    if not db_service.close_incident(incident_id, "user"):
        if db_service.get_incident(incident_id) is None:
            raise HTTPException(status_code=404, detail="Incident not found")
        raise HTTPException(status_code=409, detail="Incident is already closed")
    return {"status": "closed"}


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


@app.post(
    "/api/incidents/{incident_id}/evidence",
    response_model=EvidenceReceipt,
)
async def upload_incident_evidence(
    incident_id: UUID,
    request: Request,
    authorization: str | None = Header(default=None),
    x_content_sha256: str | None = Header(default=None),
    x_recording_id: UUID | None = Header(default=None),
) -> EvidenceReceipt:
    _require_demo_user(authorization)
    if db_service.get_incident(incident_id) is None:
        raise HTTPException(status_code=404, detail="Incident not found")

    content_type = request.headers.get("content-type", "")
    content_type = content_type.split(";", maxsplit=1)[0].strip().lower()
    if content_type not in ALLOWED_EVIDENCE_TYPES:
        raise HTTPException(
            status_code=415,
            detail="Use a supported audio recording format",
        )
    if x_content_sha256 is None or re.fullmatch(
        r"[0-9a-fA-F]{64}", x_content_sha256
    ) is None:
        raise HTTPException(
            status_code=400, detail="A valid SHA-256 fingerprint is required"
        )

    chunks: list[bytes] = []
    byte_size = 0
    async for chunk in request.stream():
        byte_size += len(chunk)
        if byte_size > MAX_EVIDENCE_BYTES:
            raise HTTPException(status_code=413, detail="Recording exceeds 25 MB")
        chunks.append(chunk)
    contents = b"".join(chunks)
    if not contents:
        raise HTTPException(status_code=400, detail="The recording is empty")

    fingerprint = hashlib.sha256(contents).hexdigest()
    if not hmac.compare_digest(fingerprint, x_content_sha256.lower()):
        raise HTTPException(
            status_code=422, detail="The recording fingerprint does not match"
        )
    try:
        return db_service.store_incident_evidence(
            incident_id,
            contents,
            fingerprint,
            content_type,
            x_recording_id
            or uuid5(NAMESPACE_URL, f"{incident_id}:{fingerprint}"),
        )
    except db_service.EvidenceConflictError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except db_service.EvidenceStorageError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.post(
    "/api/incidents/{incident_id}/evidence/verify",
    response_model=EvidenceVerification,
)
def verify_incident_evidence(
    incident_id: UUID,
    authorization: str | None = Header(default=None),
    recording_id: UUID | None = None,
) -> EvidenceVerification:
    _require_demo_user(authorization)
    if db_service.get_incident(incident_id) is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    try:
        verification = db_service.verify_incident_evidence(
            incident_id, recording_id
        )
    except db_service.EvidenceNotReadyError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except db_service.EvidenceStorageError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    if verification is None:
        raise HTTPException(status_code=404, detail="No saved evidence was found")
    return verification


@app.get("/api/check-in-timer", response_model=CheckInTimerRecord)
def read_check_in_timer(
    authorization: str | None = Header(default=None),
) -> CheckInTimerRecord:
    _require_demo_user(authorization)
    return db_service.get_check_in_timer()


@app.post("/api/check-in-timer", response_model=CheckInTimerRecord)
def start_check_in_timer(
    request: CheckInTimerStart,
    authorization: str | None = Header(default=None),
) -> CheckInTimerRecord:
    _require_demo_user(authorization)
    timer = db_service.start_check_in_timer(request.duration_minutes)
    if timer is None:
        raise HTTPException(status_code=409, detail="A check-in timer is already active")
    return timer


@app.post("/api/check-in-timer/confirm", response_model=CheckInTimerRecord)
def confirm_check_in_timer(
    authorization: str | None = Header(default=None),
) -> CheckInTimerRecord:
    _require_demo_user(authorization)
    timer = db_service.confirm_check_in_timer()
    if timer is None:
        raise HTTPException(
            status_code=409,
            detail="The check-in timer has expired or is no longer active",
        )
    return timer


@app.post("/api/check-in-timer/cancel")
def stop_check_in_timer(
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    _require_demo_user(authorization)
    if not db_service.cancel_check_in_timer():
        raise HTTPException(status_code=409, detail="No active check-in timer")
    return {"status": "cancelled"}


@app.post("/api/check-in-timer/heartbeat")
def check_in_heartbeat(
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    _require_demo_user(authorization)
    if not db_service.record_check_in_heartbeat():
        raise HTTPException(status_code=409, detail="No active check-in timer")
    return {"status": "recorded"}


@app.get("/api/contact/incidents/{incident_id}", response_model=IncidentRecord)
def read_contact_incident(incident_id: UUID, token: str) -> IncidentRecord:
    _require_deployment_configuration()
    access = db_service.get_contact_incident(incident_id, token)
    if access is None:
        raise HTTPException(status_code=404, detail="Incident link is invalid or expired")
    return access[0]


@app.post("/api/contact/incidents/{incident_id}/respond")
def contact_respond(incident_id: UUID, token: str) -> dict[str, str]:
    _require_deployment_configuration()
    if not db_service.respond_to_contact(incident_id, token):
        if db_service.get_contact_incident(incident_id, token) is None:
            raise HTTPException(
                status_code=404, detail="Incident link is invalid or expired"
            )
        raise HTTPException(status_code=409, detail="Incident is not awaiting a response")
    return {"status": "responding"}


@app.post("/api/contact/incidents/{incident_id}/close")
def contact_close(incident_id: UUID, token: str) -> dict[str, str]:
    _require_deployment_configuration()
    if not db_service.close_contact_incident(incident_id, token):
        if db_service.get_contact_incident(incident_id, token) is None:
            raise HTTPException(
                status_code=404, detail="Incident link is invalid or expired"
            )
        raise HTTPException(status_code=409, detail="Incident is already closed")
    return {"status": "closed"}


@app.post("/api/scheduler/process")
async def process_scheduled_work(
    x_scheduler_secret: str | None = Header(default=None),
) -> dict[str, int]:
    settings = get_settings()
    if settings.scheduler_secret is None:
        raise HTTPException(
            status_code=503, detail="The scheduler secret is not configured"
        )
    if x_scheduler_secret is None or not compare_digest(
        x_scheduler_secret, settings.scheduler_secret
    ):
        raise HTTPException(status_code=403, detail="Invalid scheduler secret")
    if settings.supabase_url is None or settings.supabase_service_role_key is None:
        raise HTTPException(
            status_code=503, detail="The scheduler requires Supabase persistence"
        )
    _require_deployment_configuration()
    return {"processed": await process_due_incidents()}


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
    _require_deployment_configuration()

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
