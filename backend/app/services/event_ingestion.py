"""Durable intake and validation of payment events.

Contract:
  * ingest_event() records an event in its OWN committed unit, so a later failure
    in downstream processing can never erase it.
  * Idempotency is decided by PostgreSQL: INSERT ... ON CONFLICT DO NOTHING on the
    unique constraint (merchant_id, event_id). A duplicate delivery increments
    delivery_count atomically and never creates a second row.
  * No payment/order state is changed here, no investigations are created and no
    gateway calls are made. That belongs to the event processor (a later step).
  * Every query is scoped by an explicit merchant_id.
  * Stored payloads are normalized and minimal: no email, phone, full UPI handle,
    full card data, or free-form gateway text. Gateway error metadata is kept only
    if it matches a fixed allowlist.
  * mark_event_failed() stores only a safe exception CLASS NAME, never a message.

Because ingest_event() commits, pass it a session with no unrelated pending work.
Simulated events must use Razorpay-style id prefixes: pay_, order_, rfnd_.
"""

import builtins
import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.audit import ActorType
from app.models.base import DataSource
from app.models.event import EventProcessingStatus, PaymentEvent
from app.models.merchant import Merchant
from app.services.audit import log_audit

logger = logging.getLogger("recovery_brain.ingestion")

SUPPORTED_EVENT_TYPES = frozenset(
    {
        "payment.authorized",
        "payment.captured",
        "payment.failed",
        "order.paid",
        "refund.processed",
    }
)
_PAYMENT_STATUS_FOR_EVENT = {
    "payment.authorized": "authorized",
    "payment.captured": "captured",
    "payment.failed": "failed",
}

SCHEMA_VERSION = 1
SUPPORTED_CURRENCIES = frozenset({"INR"})
MAX_AMOUNT_PAISE = 10**12
MAX_RAW_PAYLOAD_BYTES = 256 * 1024
MIN_EVENT_TIMESTAMP = 946684800  # 2000-01-01 UTC
MAX_FUTURE_SKEW = timedelta(days=1)
VALIDATION_PREFIX = "validation:"

# Gateway error metadata allowlists. Anything else is stored as "other".
# Free-form text (error_description) is never stored at all.
# NOTE: these lists are a best-effort set of Razorpay's machine values and have
# not been checked against Razorpay's current documentation.
OTHER = "other"
ERROR_CODES = frozenset({"BAD_REQUEST_ERROR", "GATEWAY_ERROR", "SERVER_ERROR"})
ERROR_SOURCES = frozenset({"customer", "business", "bank", "gateway", "internal"})
ERROR_STEPS = frozenset(
    {
        "payment_initiation",
        "payment_authentication",
        "payment_authorization",
        "payment_capture",
        "payment_verification",
    }
)
ERROR_REASONS = frozenset(
    {
        "payment_failed",
        "payment_expired",
        "payment_cancelled",
        "authentication_failed",
        "input_validation_failed",
        "gateway_technical_error",
        "bank_technical_error",
    }
)

_EVENT_ID_RE = re.compile(r"[A-Za-z0-9_.:\-]{1,128}")
_EVENT_TYPE_RE = re.compile(r"[A-Za-z0-9_.\-]{1,100}")
_PAYMENT_ID_RE = re.compile(r"pay_[A-Za-z0-9]{1,40}")
_ORDER_ID_RE = re.compile(r"order_[A-Za-z0-9]{1,40}")
_REFUND_ID_RE = re.compile(r"rfnd_[A-Za-z0-9]{1,40}")
_CURRENCY_RE = re.compile(r"[A-Z]{3}")
_LAST4_RE = re.compile(r"[0-9]{4}")
_VPA_HANDLE_RE = re.compile(r"[A-Za-z0-9.\-]{1,30}")
_BANK_RE = re.compile(r"[A-Za-z0-9_]{2,20}")
_CARD_NETWORK_RE = re.compile(r"[A-Za-z][A-Za-z ]{0,29}")
_SAFE_CLASS_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_KNOWN_METHODS = frozenset({"upi", "card", "netbanking", "wallet", "emi"})

CONFLICT_TYPE_MISMATCH = "event_type does not match payload event"
CONFLICT_BAD_DECLARED_TYPE = "invalid payload event"


# ------------------------------------------------------------------ errors


class IngestionError(Exception):
    """Base class. Raised when an event must be refused without storing anything."""


class InvalidEventIdError(IngestionError, ValueError):
    """event_id is missing, blank or malformed."""


class SignatureNotVerifiedError(IngestionError):
    """A Razorpay event arrived without signature_verified=True."""


class UnknownMerchantError(IngestionError):
    """merchant_id does not exist."""


class EventValidationError(ValueError):
    """Payload failed validation. `reason` is safe to store: it names the
    field and never contains submitted values."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# ----------------------------------------------------------------- results


class IngestionOutcome(str, Enum):
    ACCEPTED = "accepted"  # new event stored as 'received'
    IGNORED = "ignored"  # new event of an unsupported type
    REJECTED = "rejected"  # new event stored as 'failed' (validation)
    DUPLICATE = "duplicate"  # event_id already stored; delivery_count incremented


@dataclass(frozen=True)
class IngestionResult:
    outcome: IngestionOutcome
    event_pk: uuid.UUID
    event_id: str
    event_type: str
    processing_status: EventProcessingStatus
    delivery_count: int
    # A hint, not a lock: the processor must still claim the row (FOR UPDATE).
    needs_processing: bool
    reason: str | None = None


@dataclass(frozen=True)
class ValidatedEvent:
    event_type: str
    occurred_at: datetime
    razorpay_payment_id: str | None
    razorpay_order_id: str | None
    payload: dict[str, Any]


@dataclass(frozen=True)
class _Classified:
    event_type: str
    status: EventProcessingStatus
    reason: str | None
    payload: dict[str, Any]
    occurred_at: datetime | None
    razorpay_payment_id: str | None
    razorpay_order_id: str | None


# -------------------------------------------------------- field validators


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _dig(raw: dict[str, Any], *path: str) -> dict[str, Any]:
    node: Any = raw
    for key in path:
        if not isinstance(node, dict) or key not in node:
            raise EventValidationError("missing " + ".".join(path))
        node = node[key]
    if not isinstance(node, dict):
        raise EventValidationError("invalid " + ".".join(path))
    return node


def _optional_dict(raw: Any, *path: str) -> dict[str, Any] | None:
    node = raw
    for key in path:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node if isinstance(node, dict) else None


def _require_id(entity: dict[str, Any], key: str, pattern: re.Pattern, label: str) -> str:
    value = entity.get(key)
    if _is_blank(value):
        raise EventValidationError(f"missing {label}")
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise EventValidationError(f"invalid {label}")
    return value


def _optional_id(
    entity: dict[str, Any], key: str, pattern: re.Pattern, label: str
) -> str | None:
    value = entity.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise EventValidationError(f"invalid {label}")
    return value


def _require_amount(entity: dict[str, Any], key: str, label: str) -> int:
    value = entity.get(key)
    if value is None:
        raise EventValidationError(f"missing {label}")
    # bool is a subclass of int, floats and numeric strings are refused on purpose.
    if isinstance(value, bool) or not isinstance(value, int):
        raise EventValidationError(f"invalid {label}")
    if value < 1 or value > MAX_AMOUNT_PAISE:
        raise EventValidationError(f"invalid {label}")
    return value


def _require_currency(entity: dict[str, Any], key: str, label: str) -> str:
    value = entity.get(key)
    if _is_blank(value):
        raise EventValidationError(f"missing {label}")
    if not isinstance(value, str) or not _CURRENCY_RE.fullmatch(value):
        raise EventValidationError(f"invalid {label}")
    if value not in SUPPORTED_CURRENCIES:
        raise EventValidationError(f"unsupported {label}")
    return value


def _event_time(raw: dict[str, Any], now: datetime) -> datetime:
    value = raw.get("created_at")
    if value is None:
        raise EventValidationError("missing created_at")
    if isinstance(value, bool) or not isinstance(value, int):
        raise EventValidationError("invalid created_at")
    latest = int((now + MAX_FUTURE_SKEW).timestamp())
    if value < MIN_EVENT_TIMESTAMP or value > latest:
        raise EventValidationError("invalid created_at")
    return datetime.fromtimestamp(value, tz=timezone.utc)


def _match(value: Any, pattern: re.Pattern) -> str | None:
    """Return value only if it is a string that fully matches pattern."""
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _allowlisted(value: Any, allowed: frozenset[str], *, upper: bool = False) -> str | None:
    """None if absent; the normalized value if allowlisted; otherwise 'other'.
    The submitted text itself is never kept."""
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().upper() if upper else value.strip().lower()
    return normalized if normalized in allowed else OTHER


def _put(target: dict[str, Any], key: str, value: Any) -> None:
    if value is not None:
        target[key] = value


def mask_vpa(vpa: Any) -> str | None:
    """'rahul.sharma@okhdfc' -> 'ra***@okhdfc'. Returns None if not a valid VPA."""
    if not isinstance(vpa, str) or "@" not in vpa:
        return None
    local, _, handle = vpa.strip().partition("@")
    if not local or not _VPA_HANDLE_RE.fullmatch(handle):
        return None
    return f"{local[:2]}***@{handle}"


def _check_json(raw: dict[str, Any]) -> None:
    try:
        size = len(json.dumps(raw))
    except (TypeError, ValueError, RecursionError) as exc:
        raise EventValidationError("payload is not valid JSON data") from exc
    if size > MAX_RAW_PAYLOAD_BYTES:
        raise EventValidationError("payload too large")


# --------------------------------------------------------- event validation


def _payment_block(entity: dict[str, Any], expected_status: str) -> dict[str, Any]:
    payment_id = _require_id(entity, "id", _PAYMENT_ID_RE, "payment.id")
    order_id = _require_id(entity, "order_id", _ORDER_ID_RE, "payment.order_id")
    amount = _require_amount(entity, "amount", "payment.amount")
    currency = _require_currency(entity, "currency", "payment.currency")

    status = entity.get("status")
    if _is_blank(status):
        raise EventValidationError("missing payment.status")
    if status != expected_status:
        raise EventValidationError("invalid payment.status")

    raw_method = entity.get("method")
    method = raw_method.strip().lower() if isinstance(raw_method, str) else ""
    if method not in _KNOWN_METHODS:
        method = "other"

    block: dict[str, Any] = {
        "id": payment_id,
        "order_id": order_id,
        "amount_paise": amount,
        "currency": currency,
        "status": status,
        "method": method,
    }
    _put(block, "bank", _match(entity.get("bank"), _BANK_RE))

    card = entity.get("card")
    if isinstance(card, dict):
        _put(block, "card_network", _match(card.get("network"), _CARD_NETWORK_RE))
        _put(block, "card_last4", _match(card.get("last4"), _LAST4_RE))

    _put(block, "vpa_masked", mask_vpa(entity.get("vpa")))

    if status == "failed":
        # Allowlisted machine values only. error_description is free text that
        # can contain personal data, so it is deliberately never stored.
        error: dict[str, str] = {}
        for source_key, name, allowed, upper in (
            ("error_code", "code", ERROR_CODES, True),
            ("error_source", "source", ERROR_SOURCES, False),
            ("error_step", "step", ERROR_STEPS, False),
            ("error_reason", "reason", ERROR_REASONS, False),
        ):
            value = _allowlisted(entity.get(source_key), allowed, upper=upper)
            if value is not None:
                error[name] = value
        if error:
            block["error"] = error
    return block


def validate_event(
    event_type: str, raw: Any, *, now: datetime | None = None
) -> ValidatedEvent:
    """Validate a supported event and return its normalized form.
    Raises EventValidationError with a safe, value-free reason."""
    if event_type not in SUPPORTED_EVENT_TYPES:
        raise ValueError(f"validate_event only handles supported types, got {event_type!r}")
    now = now or datetime.now(timezone.utc)

    if not isinstance(raw, dict):
        raise EventValidationError("payload must be an object")
    _check_json(raw)
    occurred_at = _event_time(raw, now)
    normalized: dict[str, Any] = {"schema": SCHEMA_VERSION, "event_type": event_type}

    if event_type in _PAYMENT_STATUS_FOR_EVENT:
        entity = _dig(raw, "payload", "payment", "entity")
        block = _payment_block(entity, _PAYMENT_STATUS_FOR_EVENT[event_type])
        normalized["payment"] = block
        return ValidatedEvent(
            event_type, occurred_at, block["id"], block["order_id"], normalized
        )

    if event_type == "order.paid":
        entity = _dig(raw, "payload", "order", "entity")
        order_id = _require_id(entity, "id", _ORDER_ID_RE, "order.id")
        amount = _require_amount(entity, "amount", "order.amount")
        amount_paid = _require_amount(entity, "amount_paid", "order.amount_paid")
        currency = _require_currency(entity, "currency", "order.currency")
        status = entity.get("status")
        if _is_blank(status):
            raise EventValidationError("missing order.status")
        if status != "paid":
            raise EventValidationError("invalid order.status")
        if amount_paid < amount:
            raise EventValidationError("inconsistent order.amount_paid")
        normalized["order"] = {
            "id": order_id,
            "amount_paise": amount,
            "amount_paid_paise": amount_paid,
            "currency": currency,
            "status": status,
        }
        payment_id: str | None = None
        pay = _optional_dict(raw, "payload", "payment", "entity")
        if pay is not None:
            payment_id = _optional_id(pay, "id", _PAYMENT_ID_RE, "payment.id")
            pay_order = _optional_id(pay, "order_id", _ORDER_ID_RE, "payment.order_id")
            if pay_order is not None and pay_order != order_id:
                raise EventValidationError("payment.order_id does not match order.id")
            if payment_id is not None:
                normalized["payment"] = {"id": payment_id}
        return ValidatedEvent(event_type, occurred_at, payment_id, order_id, normalized)

    # refund.processed
    entity = _dig(raw, "payload", "refund", "entity")
    refund_id = _require_id(entity, "id", _REFUND_ID_RE, "refund.id")
    refund_payment_id = _require_id(entity, "payment_id", _PAYMENT_ID_RE, "refund.payment_id")
    amount = _require_amount(entity, "amount", "refund.amount")
    refund: dict[str, Any] = {
        "id": refund_id,
        "payment_id": refund_payment_id,
        "amount_paise": amount,
    }
    if entity.get("currency") is not None:
        refund["currency"] = _require_currency(entity, "currency", "refund.currency")
    refund_status = entity.get("status")
    if refund_status is not None:
        if refund_status != "processed":
            raise EventValidationError("invalid refund.status")
        refund["status"] = refund_status
    normalized["refund"] = refund

    refund_order_id: str | None = None
    pay = _optional_dict(raw, "payload", "payment", "entity")
    if pay is not None:
        pay_id = _optional_id(pay, "id", _PAYMENT_ID_RE, "payment.id")
        if pay_id is not None and pay_id != refund_payment_id:
            raise EventValidationError("payment.id does not match refund.payment_id")
        refund_order_id = _optional_id(pay, "order_id", _ORDER_ID_RE, "payment.order_id")
    return ValidatedEvent(
        event_type, occurred_at, refund_payment_id, refund_order_id, normalized
    )


# ------------------------------------------------------------ classification


def _best_effort(
    raw: Any, now: datetime
) -> tuple[str | None, str | None, datetime | None]:
    """Pull whatever is individually valid out of a bad payload, so the failed
    event is still searchable. Never raises."""
    try:
        pay = _optional_dict(raw, "payload", "payment", "entity")
        order = _optional_dict(raw, "payload", "order", "entity")
        refund = _optional_dict(raw, "payload", "refund", "entity")
        payment_id = _match(pay.get("id"), _PAYMENT_ID_RE) if pay else None
        if payment_id is None and refund:
            payment_id = _match(refund.get("payment_id"), _PAYMENT_ID_RE)
        order_id = _match(pay.get("order_id"), _ORDER_ID_RE) if pay else None
        if order_id is None and order:
            order_id = _match(order.get("id"), _ORDER_ID_RE)
        occurred_at = None
        if isinstance(raw, dict):
            try:
                occurred_at = _event_time(raw, now)
            except EventValidationError:
                occurred_at = None
        return payment_id, order_id, occurred_at
    except Exception:  # noqa: BLE001 - best effort by design
        return None, None, None


def _resolve_event_type(explicit: Any, payload: Any) -> tuple[Any, str | None]:
    """Reconcile the caller-supplied event_type with payload['event'].

    Returns (event_type_to_classify, conflict_reason). A conflict means the
    caller's label and the payload disagree, so the event must not be trusted
    under either name. If only one of the two is present, it is used.
    """
    declared = payload.get("event") if isinstance(payload, dict) else None
    declared_blank = _is_blank(declared)
    if not declared_blank and not isinstance(declared, str):
        return explicit, CONFLICT_BAD_DECLARED_TYPE
    if not isinstance(explicit, str):
        # None or junk: fall back to the payload, or let classification fail it.
        return (explicit if explicit is not None else (None if declared_blank else declared)), None
    if explicit.strip() == "":
        return (None if declared_blank else declared), None
    if declared_blank:
        return explicit, None
    if explicit.strip() != declared.strip():
        return explicit, CONFLICT_TYPE_MISMATCH
    return explicit, None


def _classify(
    event_type: Any, raw: Any, now: datetime, conflict: str | None = None
) -> _Classified:
    stripped = event_type.strip() if isinstance(event_type, str) else ""
    stub = {"schema": SCHEMA_VERSION, "validation_failed": True}

    if conflict is not None:
        payment_id, order_id, occurred_at = _best_effort(raw, now)
        return _Classified(
            "invalid", EventProcessingStatus.FAILED,
            f"{VALIDATION_PREFIX} {conflict}", stub, occurred_at, payment_id, order_id,
        )
    if not stripped:
        return _Classified(
            "unknown", EventProcessingStatus.FAILED,
            f"{VALIDATION_PREFIX} missing event_type", stub, None, None, None,
        )
    if not _EVENT_TYPE_RE.fullmatch(stripped):
        return _Classified(
            "invalid", EventProcessingStatus.FAILED,
            f"{VALIDATION_PREFIX} invalid event_type", stub, None, None, None,
        )
    if stripped not in SUPPORTED_EVENT_TYPES:
        # The raw body is deliberately NOT stored: we don't know what it contains.
        return _Classified(
            stripped, EventProcessingStatus.IGNORED, None,
            {"schema": SCHEMA_VERSION, "event_type": stripped, "note": "unsupported_event_type"},
            None, None, None,
        )
    try:
        validated = validate_event(stripped, raw, now=now)
    except EventValidationError as exc:
        payment_id, order_id, occurred_at = _best_effort(raw, now)
        return _Classified(
            stripped, EventProcessingStatus.FAILED,
            f"{VALIDATION_PREFIX} {exc.reason}",
            {"schema": SCHEMA_VERSION, "event_type": stripped, "validation_failed": True},
            occurred_at, payment_id, order_id,
        )
    return _Classified(
        stripped, EventProcessingStatus.RECEIVED, None, validated.payload,
        validated.occurred_at, validated.razorpay_payment_id, validated.razorpay_order_id,
    )


# --------------------------------------------------------- intake policies


def _validate_event_id(event_id: Any) -> str:
    if not isinstance(event_id, str) or not event_id.strip():
        raise InvalidEventIdError("event_id is required.")
    clean = event_id.strip()
    if not _EVENT_ID_RE.fullmatch(clean):
        raise InvalidEventIdError("event_id has invalid characters or is too long.")
    return clean


def _enforce_signature_policy(source: DataSource, signature_verified: bool | None) -> bool | None:
    if source is DataSource.RAZORPAY:
        if signature_verified is not True:
            raise SignatureNotVerifiedError("Razorpay events require signature_verified=True.")
        return True
    if signature_verified is not None:
        raise IngestionError("Simulated events must not carry a signature result.")
    return None


def _actor_for(source: DataSource) -> tuple[ActorType, str]:
    if source is DataSource.RAZORPAY:
        return ActorType.WEBHOOK, "razorpay_webhook"
    return ActorType.SYSTEM, "simulator"


def _needs_processing(status: EventProcessingStatus, error: str | None) -> bool:
    if status is EventProcessingStatus.RECEIVED:
        return True
    if status is EventProcessingStatus.FAILED:
        return not (error or "").startswith(VALIDATION_PREFIX)
    return False


_NEW_EVENT_AUDIT_ACTION = {
    EventProcessingStatus.RECEIVED: "event.received",
    EventProcessingStatus.IGNORED: "event.ignored_unsupported",
    EventProcessingStatus.FAILED: "event.validation_failed",
}
_NEW_EVENT_OUTCOME = {
    EventProcessingStatus.RECEIVED: IngestionOutcome.ACCEPTED,
    EventProcessingStatus.IGNORED: IngestionOutcome.IGNORED,
    EventProcessingStatus.FAILED: IngestionOutcome.REJECTED,
}


# ------------------------------------------------------------- persistence


def _record_event(
    db: Session,
    *,
    merchant_id: uuid.UUID,
    source: DataSource,
    event_id: str,
    classified: _Classified,
    stored_signature: bool | None,
    now: datetime,
) -> IngestionResult:
    table = PaymentEvent.__table__
    actor_type, actor_id = _actor_for(source)
    final_on_arrival = classified.status in (
        EventProcessingStatus.IGNORED,
        EventProcessingStatus.FAILED,
    )

    new_pk = uuid.uuid4()
    values: dict[str, Any] = {
        "id": new_pk,
        "merchant_id": merchant_id,
        "source": source,
        "event_id": event_id,
        "event_type": classified.event_type,
        "razorpay_payment_id": classified.razorpay_payment_id,
        "razorpay_order_id": classified.razorpay_order_id,
        "delivery_count": 1,
        "is_out_of_order": False,
        "signature_verified": stored_signature,
        "processing_status": classified.status,
        "processing_error": classified.reason,
        "payload": classified.payload,
    }
    if classified.occurred_at is not None:
        values["occurred_at"] = classified.occurred_at
    if final_on_arrival:
        values["processed_at"] = now

    insert_stmt = (
        pg_insert(table)
        .values(**values)
        .on_conflict_do_nothing(index_elements=["merchant_id", "event_id"])
        .returning(table.c.id)
    )
    duplicate_stmt = (
        update(table)
        .where(table.c.merchant_id == merchant_id, table.c.event_id == event_id)
        .values(delivery_count=table.c.delivery_count + 1)
        .returning(
            table.c.id,
            table.c.event_type,
            table.c.processing_status,
            table.c.processing_error,
            table.c.delivery_count,
        )
    )

    # Normally one pass. A second pass only happens if the conflicting row was
    # deleted between the two statements, which would be unusual.
    for _attempt in range(3):
        inserted_pk = db.execute(insert_stmt).scalar_one_or_none()
        if inserted_pk is not None:
            log_audit(
                db,
                merchant_id=merchant_id,
                actor_type=actor_type,
                actor_id=actor_id,
                action=_NEW_EVENT_AUDIT_ACTION[classified.status],
                entity_type="payment_event",
                entity_id=inserted_pk,
                details={
                    "event_id": event_id,
                    "event_type": classified.event_type,
                    "source": source,
                    "signature_verified": stored_signature,
                    "reason": classified.reason,
                },
            )
            reason = classified.reason or (
                "unsupported event type"
                if classified.status is EventProcessingStatus.IGNORED
                else None
            )
            return IngestionResult(
                outcome=_NEW_EVENT_OUTCOME[classified.status],
                event_pk=inserted_pk,
                event_id=event_id,
                event_type=classified.event_type,
                processing_status=classified.status,
                delivery_count=1,
                needs_processing=classified.status is EventProcessingStatus.RECEIVED,
                reason=reason,
            )

        row = db.execute(duplicate_stmt).one_or_none()
        if row is not None:
            needs = _needs_processing(row.processing_status, row.processing_error)
            log_audit(
                db,
                merchant_id=merchant_id,
                actor_type=actor_type,
                actor_id=actor_id,
                action="event.redelivered" if needs else "event.duplicate_ignored",
                entity_type="payment_event",
                entity_id=row.id,
                details={
                    "event_id": event_id,
                    "event_type": row.event_type,
                    "delivery_count": row.delivery_count,
                    "processing_status": row.processing_status,
                    "needs_processing": needs,
                    "event_type_mismatch": row.event_type != classified.event_type,
                },
            )
            return IngestionResult(
                outcome=IngestionOutcome.DUPLICATE,
                event_pk=row.id,
                event_id=event_id,
                event_type=row.event_type,
                processing_status=row.processing_status,
                delivery_count=row.delivery_count,
                needs_processing=needs,
                reason=row.processing_error,
            )

    raise IngestionError("Event row could not be created or located.")


# ------------------------------------------------------------- public API


def ingest_event(
    db: Session,
    *,
    merchant_id: uuid.UUID,
    source: DataSource,
    event_id: str | None,
    event_type: str | None,
    payload: Any,
    signature_verified: bool | None = None,
    now: datetime | None = None,
) -> IngestionResult:
    """Durably record one inbound event and COMMIT.

    Raises (nothing is stored): InvalidEventIdError, SignatureNotVerifiedError,
    UnknownMerchantError, IngestionError. Everything else about a bad payload is
    recorded as a 'failed' or 'ignored' event instead of raising.

    If both event_type and payload['event'] are present and differ, the event is
    recorded as failed (validation) and is never processed under either name.
    """
    source = DataSource(source)
    clean_event_id = _validate_event_id(event_id)
    try:
        stored_signature = _enforce_signature_policy(source, signature_verified)
    except SignatureNotVerifiedError:
        logger.warning(
            "refused unverified razorpay event",
            extra={"extra_fields": {"merchant_id": str(merchant_id)}},
        )
        raise
    now = now or datetime.now(timezone.utc)

    resolved_type, conflict = _resolve_event_type(event_type, payload)
    classified = _classify(resolved_type, payload, now, conflict)

    if db.scalar(select(Merchant.id).where(Merchant.id == merchant_id)) is None:
        raise UnknownMerchantError("Unknown merchant.")

    try:
        result = _record_event(
            db,
            merchant_id=merchant_id,
            source=source,
            event_id=clean_event_id,
            classified=classified,
            stored_signature=stored_signature,
            now=now,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    logger.info(
        "event ingested",
        extra={
            "extra_fields": {
                "merchant_id": str(merchant_id),
                "event_id": clean_event_id,
                "outcome": result.outcome.value,
                "delivery_count": result.delivery_count,
            }
        },
    )
    return result


def _safe_error_label(error: Any) -> str:
    """Return a value-free label for a processing failure.

    Only an exception CLASS NAME is ever returned. Exception messages are never
    read, and arbitrary strings are never echoed: a string is accepted only if it
    is exactly the name of a built-in exception class.
    """
    name: str | None = None
    if isinstance(error, BaseException):
        name = type(error).__name__
    elif isinstance(error, type) and issubclass(error, BaseException):
        name = error.__name__
    elif isinstance(error, str):
        candidate = getattr(builtins, error, None)
        if isinstance(candidate, type) and issubclass(candidate, BaseException):
            name = error
    if name is None or not _SAFE_CLASS_NAME_RE.fullmatch(name):
        return "unknown error"
    return name


def mark_event_failed(
    db: Session,
    *,
    merchant_id: uuid.UUID,
    event_pk: uuid.UUID,
    error: BaseException | type[BaseException] | str | None,
) -> bool:
    """Record that downstream processing failed, in its own committed unit.

    Call this AFTER rolling back the failed work. Only 'received' events and
    processing failures can be (re)marked; processed, ignored and
    validation-failed events are left alone.

    Privacy: only a safe exception class name is persisted, e.g.
    'processing: RuntimeError'. Exception messages are never stored, in any
    sanitized form. If the class name is missing or unsafe the stored value is
    'processing: unknown error'. Pass the caught exception itself. Returns True
    if a row changed.
    """
    table = PaymentEvent.__table__
    message = "processing: " + _safe_error_label(error)
    markable = or_(
        table.c.processing_status == EventProcessingStatus.RECEIVED,
        and_(
            table.c.processing_status == EventProcessingStatus.FAILED,
            or_(
                table.c.processing_error.is_(None),
                ~table.c.processing_error.like(f"{VALIDATION_PREFIX}%"),
            ),
        ),
    )
    try:
        row = db.execute(
            update(table)
            .where(table.c.merchant_id == merchant_id, table.c.id == event_pk, markable)
            .values(processing_status=EventProcessingStatus.FAILED, processing_error=message)
            .returning(table.c.id, table.c.event_id, table.c.event_type)
        ).one_or_none()
        if row is None:
            db.rollback()
            return False
        log_audit(
            db,
            merchant_id=merchant_id,
            actor_type=ActorType.SYSTEM,
            actor_id="event_processor",
            action="event.processing_failed",
            entity_type="payment_event",
            entity_id=row.id,
            details={"event_id": row.event_id, "event_type": row.event_type, "error": message},
        )
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise


def get_event_by_event_id(
    db: Session, merchant_id: uuid.UUID, event_id: str
) -> PaymentEvent | None:
    """Merchant-scoped lookup. populate_existing refreshes rows already in the
    session, because ingestion updates rows with Core statements."""
    return db.scalar(
        select(PaymentEvent)
        .where(PaymentEvent.merchant_id == merchant_id, PaymentEvent.event_id == event_id.strip())
        .execution_options(populate_existing=True)
    )