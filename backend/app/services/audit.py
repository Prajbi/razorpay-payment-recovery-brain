
import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.models.audit import ActorType, AuditLog

REDACTED = "[REDACTED]"

SENSITIVE_FRAGMENTS = (
    "password",
    "secret",
    "token",
    "authorization",
    "api_key",
    "apikey",
    "credential",
    "signature",
    "hash",
)

SAFE_KEYS = {"signature_verified"}

MAX_DEPTH = 6
MAX_ITEMS = 100
MAX_STRING = 2000


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    if lowered in SAFE_KEYS:
        return False
    return any(fragment in lowered for fragment in SENSITIVE_FRAGMENTS)


def sanitize_details(value: Any, _depth: int = 0) -> Any:
    """Return a JSON-safe copy of value with sensitive keys redacted."""

    if _depth >= MAX_DEPTH:
        return "[TRUNCATED]"

    # Check enums before str/int checks because some enums inherit from them.
    if isinstance(value, enum.Enum):
        return sanitize_details(value.value, _depth)

    if value is None or isinstance(value, (bool, int, float)):
        return value

    if isinstance(value, str):
        return value if len(value) <= MAX_STRING else value[:MAX_STRING] + "...[TRUNCATED]"

    if isinstance(value, (uuid.UUID, Decimal)):
        return str(value)

    if isinstance(value, (datetime, date)):
        return value.isoformat()

    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}

        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_ITEMS:
                cleaned["_truncated"] = True
                break

            key_str = str(key.value if isinstance(key, enum.Enum) else key)

            cleaned[key_str] = (
                REDACTED
                if _is_sensitive(key_str)
                else sanitize_details(item, _depth + 1)
            )

        return cleaned

    if isinstance(value, (list, tuple, set, frozenset)):
        items = list(value)
        result = [
            sanitize_details(item, _depth + 1)
            for item in items[:MAX_ITEMS]
        ]

        if len(items) > MAX_ITEMS:
            result.append("[TRUNCATED]")

        return result

    return str(value)[:MAX_STRING]


def _check_length(
    name: str,
    value: str | None,
    limit: int,
    required: bool = False,
) -> None:
    if value is None:
        if required:
            raise ValueError(f"{name} is required.")
        return

    if required and not value.strip():
        raise ValueError(f"{name} is required.")

    if len(value) > limit:
        raise ValueError(f"{name} must be at most {limit} characters.")


def log_audit(
    db: Session,
    *,
    merchant_id: uuid.UUID,
    actor_type: ActorType,
    action: str,
    actor_id: str | None = None,
    entity_type: str | None = None,
    entity_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> AuditLog:
    """Add one audit row to the caller's transaction.

    Uses flush(), not commit(), so the audit row is committed or rolled
    back together with the business change it describes.
    """

    _check_length("action", action, 100, required=True)
    _check_length("entity_type", entity_type, 50)
    _check_length("actor_id", actor_id, 320)
    _check_length("ip_address", ip_address, 64)

    entry = AuditLog(
        merchant_id=merchant_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details=sanitize_details(details or {}),
        ip_address=ip_address,
    )

    db.add(entry)
    db.flush()

    return entry
