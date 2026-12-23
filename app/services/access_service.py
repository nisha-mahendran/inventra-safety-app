import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe
from typing import Any

from app.config import get_settings
from app.schemas import DemoSession


_USER_SESSION_LIFETIME = timedelta(hours=12)
_DEMO_ACCESS_SECRET = token_urlsafe(32)


def create_demo_user_session() -> DemoSession:
    expires_at = datetime.now(timezone.utc) + _USER_SESSION_LIFETIME
    payload = {
        "role": "user",
        "exp": int(expires_at.timestamp()),
    }
    encoded_payload = _encode(json.dumps(payload, separators=(",", ":")).encode())
    signature = _sign(encoded_payload)
    return DemoSession(
        access_token=f"{encoded_payload}.{signature}",
        expires_at=expires_at,
    )


def is_demo_user_token_valid(token: str) -> bool:
    try:
        encoded_payload, signature = token.split(".", maxsplit=1)
        if not hmac.compare_digest(signature, _sign(encoded_payload)):
            return False
        payload: dict[str, Any] = json.loads(_decode(encoded_payload))
        return (
            payload.get("role") == "user"
            and isinstance(payload.get("exp"), int)
            and payload["exp"] > int(datetime.now(timezone.utc).timestamp())
        )
    except (ValueError, TypeError, json.JSONDecodeError):
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _sign(value: str) -> str:
    secret_value = get_settings().access_token_secret or _DEMO_ACCESS_SECRET
    secret = secret_value.encode("utf-8")
    digest = hmac.new(secret, value.encode("utf-8"), hashlib.sha256).digest()
    return _encode(digest)


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
