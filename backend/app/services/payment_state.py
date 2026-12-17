"""Payment state processing: pure planning logic (Part 1).

Everything here is database-free. Functions take plain snapshots and return
decisions as data. Part 2 adds apply_event(), which loads rows under locks
(event -> order -> payment, every query merchant-scoped), calls these functions
and performs the writes. Nothing in this module commits or rolls back.

Money is integer paise throughout.
"""

import enum
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.models.base import DataSource
from app.models.event import EventProcessingStatus
from app.models.order import GatewayOrderStatus
from app.models.payment import PaymentStatus


# ------------------------------------------------------------------ errors
# Stored by CLASS NAME only (via mark_event_failed(error=exc)). Never put
# payload text in an exception message that could be logged elsewhere.


class PaymentStateError(Exception):
    """Base class for payment state processing failures."""


class RetryablePaymentStateError(PaymentStateError):
    """Retrying later may succeed (the missing record may arrive)."""


class PaymentNotFoundError(RetryablePaymentStateError):
    """A refund arrived before its payment exists."""


class PaymentNotCapturedError(RetryablePaymentStateError):
    """A refund arrived before the payment was captured."""


class TerminalPaymentStateError(PaymentStateError):
    """Retrying will fail the same way."""


class EventNotFoundError(TerminalPaymentStateError):
    """No such event for this merchant."""


class SourceMismatchError(TerminalPaymentStateError):
    """Simulated and real Razorpay data would be mixed."""


class DataMismatchError(TerminalPaymentStateError):
    """Incoming data contradicts stored data. Stored money is never overwritten."""


class RefundConflictError(TerminalPaymentStateError):
    """The same refund id was seen with two different amounts."""


class RefundExceedsPaymentError(TerminalPaymentStateError):
    """Refund total would exceed the payment amount."""


class UnsupportedEventTypeError(TerminalPaymentStateError):
    """Event type is not handled by payment state processing."""


# Class names the orchestrator may retry. IntegrityError / OperationalError are
# a lost unique-index race and a lock timeout or deadlock.
RETRYABLE_ERROR_NAMES = frozenset(
    {"PaymentNotFoundError", "PaymentNotCapturedError", "IntegrityError", "OperationalError"}
)

# Review reasons surfaced by planners (Part 2 turns these into audit rows).
REVIEW_PROVISIONAL_ALREADY_PAID = "provisional_order_already_paid"


# ---------------------------------------------------------------- outcomes


class ApplyOutcome(str, enum.Enum):
    APPLIED = "applied"
    STALE = "stale"  # older than stored state; status unchanged, gaps backfilled
    NOOP = "noop"  # same state again
    DUPLICATE_REFUND_IGNORED = "duplicate_refund_ignored"
    ALREADY_FINAL = "already_final"


# ----------------------------------------------------- payment transitions

_PAYMENT_RANK = {
    PaymentStatus.CREATED: 0,
    PaymentStatus.FAILED: 1,
    PaymentStatus.AUTHORIZED: 2,
    PaymentStatus.CAPTURED: 3,
    PaymentStatus.REFUNDED: 4,
}
_TIMESTAMP_FIELD = {
    PaymentStatus.AUTHORIZED: "authorized_at",
    PaymentStatus.CAPTURED: "captured_at",
    PaymentStatus.FAILED: "failed_at",
}


@dataclass(frozen=True)
class TransitionDecision:
    outcome: ApplyOutcome
    new_status: PaymentStatus
    # Only the timestamp columns to write. Existing values are never cleared,
    # so failed_at and error history survive a later success.
    timestamp_updates: dict[str, datetime] = field(default_factory=dict)
    # True when the event arrived behind stored state (stale, or a capture that
    # is older than a recorded failure).
    out_of_order: bool = False


def payment_state_clock(
    authorized_at: datetime | None,
    captured_at: datetime | None,
    failed_at: datetime | None,
) -> datetime | None:
    """Latest non-null state timestamp, or None if the payment has none."""
    values = [v for v in (authorized_at, captured_at, failed_at) if v is not None]
    return max(values) if values else None


def decide_payment_transition(
    current: PaymentStatus | None,
    *,
    authorized_at: datetime | None,
    captured_at: datetime | None,
    failed_at: datetime | None,
    incoming: PaymentStatus,
    event_time: datetime,
) -> TransitionDecision:
    """Decide how a payment event changes a payment.

    Rules: captured is never downgraded; failed is never final; a capture
    always applies even if older than a recorded failure (flagged out-of-order);
    authorized vs failed is decided by time, with ties going to the higher rank
    (authorized beats failed); stale events only backfill NULL timestamps.
    """
    if incoming not in _TIMESTAMP_FIELD:
        raise ValueError("incoming status must be authorized, captured or failed")
    column = _TIMESTAMP_FIELD[incoming]
    stored = {
        "authorized_at": authorized_at,
        "captured_at": captured_at,
        "failed_at": failed_at,
    }

    def latest() -> dict[str, datetime]:
        existing = stored[column]
        return {column: event_time} if existing is None or event_time > existing else {}

    def backfill() -> dict[str, datetime]:
        return {column: event_time} if stored[column] is None else {}

    if current is None or current == PaymentStatus.CREATED:
        return TransitionDecision(ApplyOutcome.APPLIED, incoming, latest(), False)

    clock = payment_state_clock(authorized_at, captured_at, failed_at)

    if current in (PaymentStatus.CAPTURED, PaymentStatus.REFUNDED):
        if current == PaymentStatus.CAPTURED and incoming == PaymentStatus.CAPTURED:
            return TransitionDecision(ApplyOutcome.NOOP, current, backfill(), False)
        return TransitionDecision(ApplyOutcome.STALE, current, backfill(), True)

    # current is AUTHORIZED or FAILED from here on.
    if incoming == PaymentStatus.CAPTURED:
        older = clock is not None and event_time < clock
        return TransitionDecision(ApplyOutcome.APPLIED, incoming, latest(), older)

    if incoming == current:
        return TransitionDecision(ApplyOutcome.NOOP, current, backfill(), False)

    newer = (
        clock is None
        or event_time > clock
        or (event_time == clock and _PAYMENT_RANK[incoming] > _PAYMENT_RANK[current])
    )
    if newer:
        return TransitionDecision(ApplyOutcome.APPLIED, incoming, latest(), False)
    return TransitionDecision(ApplyOutcome.STALE, current, backfill(), True)


# ------------------------------------------------------------------ refunds


class RefundAction(str, enum.Enum):
    APPLY = "apply"
    DUPLICATE = "duplicate"


@dataclass(frozen=True)
class RefundEventRecord:
    """A stored refund event, in ANY processing status, as read from the
    merchant's own payment_events rows (never another merchant's)."""

    event_pk: uuid.UUID
    refund_id: str
    razorpay_payment_id: str
    amount_paise: int
    processing_status: EventProcessingStatus


@dataclass(frozen=True)
class RefundPlan:
    action: RefundAction
    # None for DUPLICATE (nothing is written).
    refund_total_paise: int | None = None
    new_status: PaymentStatus | None = None


def plan_refund(
    *,
    razorpay_payment_id: str,
    payment_amount_paise: int,
    payment_status: PaymentStatus,
    refund_id: str,
    refund_amount_paise: int,
    related_events: Sequence[RefundEventRecord],
) -> RefundPlan:
    """Plan a refund. `related_events` excludes the event being applied and
    contains (a) every merchant event with this refund id, any status, and
    (b) every processed refund event for this payment.

    The total is recomputed from distinct processed refund ids; it is never an
    increment on a stored value.
    """
    if isinstance(refund_amount_paise, bool) or not isinstance(refund_amount_paise, int) \
            or refund_amount_paise <= 0:
        raise ValueError("refund amount must be a positive integer of paise")

    # 1. Conflicts on this refund id, from events in ANY status, are never ignored.
    same_id = [e for e in related_events if e.refund_id == refund_id]
    for other in same_id:
        if other.razorpay_payment_id != razorpay_payment_id:
            raise DataMismatchError("refund id is already recorded against another payment")
        if other.amount_paise != refund_amount_paise:
            raise RefundConflictError("refund id is already recorded with a different amount")

    # 2. Only a PROCESSED identical refund makes this one a duplicate.
    if any(e.processing_status == EventProcessingStatus.PROCESSED for e in same_id):
        return RefundPlan(RefundAction.DUPLICATE)

    # 3. A refund needs a captured payment (retryable until the capture applies).
    if payment_status not in (PaymentStatus.CAPTURED, PaymentStatus.REFUNDED):
        raise PaymentNotCapturedError("payment is not captured yet")

    # 4. Distinct processed refund ids for this payment.
    prior: dict[str, int] = {}
    for other in related_events:
        if (
            other.processing_status != EventProcessingStatus.PROCESSED
            or other.razorpay_payment_id != razorpay_payment_id
            or other.refund_id == refund_id
        ):
            continue
        if other.refund_id in prior and prior[other.refund_id] != other.amount_paise:
            raise RefundConflictError("a refund id is recorded with different amounts")
        prior[other.refund_id] = other.amount_paise

    total = sum(prior.values()) + refund_amount_paise
    if total > payment_amount_paise:
        raise RefundExceedsPaymentError("refund total would exceed the payment amount")

    new_status = (
        PaymentStatus.REFUNDED if total == payment_amount_paise else PaymentStatus.CAPTURED
    )
    return RefundPlan(RefundAction.APPLY, total, new_status)


# ------------------------------------------------------------------- orders

_GATEWAY_RANK = {
    GatewayOrderStatus.CREATED: 0,
    GatewayOrderStatus.ATTEMPTED: 1,
    GatewayOrderStatus.PAID: 2,
}
_COUNTS_AS_PAID = (PaymentStatus.CAPTURED, PaymentStatus.REFUNDED)


def _is_strict_int(value: Any) -> bool:
    """True only for a real int. bool is a subclass of int and is excluded."""
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class OrderSnapshot:
    amount_paise: int
    amount_paid_paise: int
    gateway_status: GatewayOrderStatus
    is_provisional: bool
    paid_at: datetime | None
    currency: str
    source: DataSource


@dataclass(frozen=True)
class PaymentSnapshot:
    status: PaymentStatus
    amount_paise: int


@dataclass(frozen=True)
class OrderUpdate:
    amount_paid_paise: int
    gateway_status: GatewayOrderStatus
    paid_at: datetime | None
    # Set when the stored order is in an inconsistent state that a human or a
    # reconciliation step should look at. The state is never silently "fixed".
    needs_review: bool = False
    review_reason: str | None = None


def gross_captured_paise(payments: Sequence[PaymentSnapshot]) -> int:
    """Gross of captured and refunded payments. Refunds do not reduce it; net
    revenue is an analytics concern."""
    return sum(p.amount_paise for p in payments if p.status in _COUNTS_AS_PAID)


def plan_order_update(
    order: OrderSnapshot,
    payments: Sequence[PaymentSnapshot],
    *,
    trigger_time: datetime,
) -> OrderUpdate:
    """Recompute order money and gateway status after a payment event.

    Recomputed, never incremented, so replays cannot double count. Stored as
    max(existing, computed), so it never lowers. merchant_status is never
    touched by gateway events.

    Provisional invariant: this function NEVER promotes a provisional order to
    PAID. Provisional orders are capped at ATTEMPTED; only order.paid may mark
    them paid. If a provisional order is somehow already PAID (inconsistent
    state), the status is NOT regressed and paid_at is left exactly as stored
    (nothing is fabricated); the result carries needs_review=True so Part 2 can
    write an audit row. It does not raise, because raising would block every
    later payment event on that order.
    """
    computed = gross_captured_paise(payments)
    amount_paid = max(order.amount_paid_paise, computed)

    if order.is_provisional and order.gateway_status == GatewayOrderStatus.PAID:
        return OrderUpdate(
            amount_paid_paise=amount_paid,
            gateway_status=order.gateway_status,
            paid_at=order.paid_at,
            needs_review=True,
            review_reason=REVIEW_PROVISIONAL_ALREADY_PAID,
        )

    status = order.gateway_status
    if payments and _GATEWAY_RANK[status] < _GATEWAY_RANK[GatewayOrderStatus.ATTEMPTED]:
        status = GatewayOrderStatus.ATTEMPTED

    # Promotion to PAID is only reachable for trusted (non-provisional) orders.
    if (
        not order.is_provisional
        and computed > 0
        and computed >= order.amount_paise
        and _GATEWAY_RANK[status] < _GATEWAY_RANK[GatewayOrderStatus.PAID]
    ):
        status = GatewayOrderStatus.PAID

    paid_at = order.paid_at
    if status == GatewayOrderStatus.PAID and paid_at is None:
        paid_at = trigger_time
    return OrderUpdate(amount_paid, status, paid_at)


class OrderPaidAction(str, enum.Enum):
    CREATE = "create"
    CORRECT_PROVISIONAL = "correct_provisional"
    ADVANCE = "advance"
    NOOP = "noop"


@dataclass(frozen=True)
class OrderPaidPlan:
    action: OrderPaidAction
    amount_paise: int
    amount_paid_paise: int
    gateway_status: GatewayOrderStatus
    paid_at: datetime
    is_provisional: bool
    # Audit evidence for a correction (integer paise only); None otherwise.
    previous_amount_paise: int | None = None


def check_order_identity(
    *,
    order_source: DataSource,
    order_currency: str,
    incoming_source: DataSource,
    incoming_currency: str,
) -> None:
    """Raise if an incoming event would mix sources or currencies on an order."""
    if order_source != incoming_source:
        raise SourceMismatchError("event source differs from the order source")
    if order_currency != incoming_currency:
        raise DataMismatchError("event currency differs from the order currency")


def check_payment_identity(
    *,
    stored_source: DataSource,
    stored_amount_paise: int,
    stored_currency: str,
    stored_order_pk: uuid.UUID,
    incoming_source: DataSource,
    incoming_amount_paise: int,
    incoming_currency: str,
    locked_order_pk: uuid.UUID,
) -> None:
    """Raise if an existing payment contradicts an incoming payment event.
    Stored money is never overwritten."""
    if stored_source != incoming_source:
        raise SourceMismatchError("event source differs from the payment source")
    if stored_order_pk != locked_order_pk:
        raise DataMismatchError("payment id already exists under a different order")
    if stored_amount_paise != incoming_amount_paise:
        raise DataMismatchError("payment amount differs from the stored amount")
    if stored_currency != incoming_currency:
        raise DataMismatchError("payment currency differs from the stored currency")


def plan_order_paid(
    order: OrderSnapshot | None,
    payments: Sequence[PaymentSnapshot],
    *,
    event_source: DataSource,
    payload_amount_paise: int,
    payload_paid_paise: int,
    currency: str,
    trigger_time: datetime,
) -> OrderPaidPlan:
    """Plan an order.paid event. Only this event may correct a provisional order,
    and it never rewrites a trusted (non-provisional) amount. It never creates
    or modifies payments.

    Both payload amounts must be real ints (bool excluded); amount > 0 and
    paid >= amount. Anything else raises DataMismatchError before any other
    check.
    """
    if not _is_strict_int(payload_amount_paise) or not _is_strict_int(payload_paid_paise):
        raise DataMismatchError("order.paid amounts must be integers of paise")
    if payload_amount_paise <= 0 or payload_paid_paise < payload_amount_paise:
        raise DataMismatchError("order.paid amounts are inconsistent")

    if order is None:
        return OrderPaidPlan(
            action=OrderPaidAction.CREATE,
            amount_paise=payload_amount_paise,
            amount_paid_paise=payload_paid_paise,
            gateway_status=GatewayOrderStatus.PAID,
            paid_at=trigger_time,
            is_provisional=False,
        )

    check_order_identity(
        order_source=order.source,
        order_currency=order.currency,
        incoming_source=event_source,
        incoming_currency=currency,
    )
    amount_paid = max(
        order.amount_paid_paise, payload_paid_paise, gross_captured_paise(payments)
    )
    paid_at = order.paid_at or trigger_time

    if order.is_provisional:
        if any(p.amount_paise > payload_amount_paise for p in payments):
            raise DataMismatchError("a local payment exceeds the order amount in order.paid")
        return OrderPaidPlan(
            action=OrderPaidAction.CORRECT_PROVISIONAL,
            amount_paise=payload_amount_paise,
            amount_paid_paise=amount_paid,
            gateway_status=GatewayOrderStatus.PAID,
            paid_at=paid_at,
            is_provisional=False,
            previous_amount_paise=order.amount_paise,
        )

    if order.amount_paise != payload_amount_paise:
        raise DataMismatchError("order.paid amount differs from the trusted order amount")

    already_done = (
        order.gateway_status == GatewayOrderStatus.PAID
        and order.paid_at is not None
        and order.amount_paid_paise >= amount_paid
    )
    return OrderPaidPlan(
        action=OrderPaidAction.NOOP if already_done else OrderPaidAction.ADVANCE,
        amount_paise=order.amount_paise,
        amount_paid_paise=amount_paid,
        gateway_status=GatewayOrderStatus.PAID,
        paid_at=paid_at,
        is_provisional=False,
    )