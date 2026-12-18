
"""Database-backed payment event application.

Uses the caller's transaction. Never commits or rolls back.
"""

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.audit import ActorType
from app.models.event import EventProcessingStatus, PaymentEvent
from app.models.order import Order, GatewayOrderStatus, OrderKind
from app.models.payment import Payment, PaymentMethod, PaymentStatus
from app.services.audit import log_audit

from app.services.payment_state import (
    ApplyOutcome,
    DataMismatchError,
    EventNotFoundError,
    PaymentNotFoundError,
    SourceMismatchError,
    UnsupportedEventTypeError,
    RETRYABLE_ERROR_NAMES,
    check_order_identity,
    check_payment_identity,
    decide_payment_transition,
    plan_order_paid,
    plan_order_update,
    plan_refund,
    OrderSnapshot,
    PaymentSnapshot,
    RefundEventRecord,
)


class EventApplicationError(Exception):
    """Base error for database-backed event application."""


class InvalidEventPayloadError(EventApplicationError):
    """Stored normalized payload is incomplete or invalid."""


def _required_dict(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise InvalidEventPayloadError(f"invalid {name}")
    return value


def _required_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidEventPayloadError(f"invalid {name}")
    return value.strip()


def _required_amount(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidEventPayloadError(f"invalid {name}")
    return value


def _event_time(event: PaymentEvent) -> datetime:
    value = event.occurred_at
    if value is None:
        raise InvalidEventPayloadError("missing event timestamp")
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _payment_method(value: Any) -> PaymentMethod:
    if not isinstance(value, str):
        return PaymentMethod.OTHER
    try:
        return PaymentMethod(value.strip().lower())
    except ValueError:
        return PaymentMethod.OTHER


def _payment_block(event: PaymentEvent) -> dict[str, Any]:
    payload = _required_dict(event.payload, "payload")
    return _required_dict(payload.get("payment"), "payment")


def _order_block(event: PaymentEvent) -> dict[str, Any]:
    payload = _required_dict(event.payload, "payload")
    return _required_dict(payload.get("order"), "order")


def _refund_block(event: PaymentEvent) -> dict[str, Any]:
    payload = _required_dict(event.payload, "payload")
    return _required_dict(payload.get("refund"), "refund")


def _locked_order(
    db: Session,
    merchant_id: uuid.UUID,
    event: PaymentEvent,
    gateway_order_id: str,
) -> Order:
    order = db.scalar(
        select(Order)
        .where(
            Order.merchant_id == merchant_id,
            Order.razorpay_order_id == gateway_order_id,
        )
        .with_for_update()
    )

    if order is None:
        raise PaymentNotFoundError("order not found")

    if event.order_id is not None and event.order_id != order.id:
        raise DataMismatchError("event order reference mismatch")

    event.order_id = order.id
    return order


def _locked_payments(
    db: Session,
    merchant_id: uuid.UUID,
    order: Order,
) -> list[Payment]:
    statement = (
        select(Payment)
        .where(
            Payment.merchant_id == merchant_id,
            Payment.order_id == order.id,
        )
        .order_by(Payment.id)
        .with_for_update()
    )
    return list(db.scalars(statement).all())


def _find_payment_by_gateway_id(
    payments: list[Payment],
    razorpay_payment_id: str,
) -> Payment | None:
    return next(
        (
            payment
            for payment in payments
            if payment.razorpay_payment_id == razorpay_payment_id
        ),
        None,
    )


def _audit_event(
    db: Session,
    merchant_id: uuid.UUID,
    event: PaymentEvent,
    action: str,
    *,
    entity_type: str | None = None,
    entity_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    log_audit(
        db,
        merchant_id=merchant_id,
        actor_type=ActorType.SYSTEM,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details={
            "event_id": str(event.id),
            "event_type": event.event_type,
            **(details or {}),
        },
    )


def _order_snapshot(order: Order) -> OrderSnapshot:
    return OrderSnapshot(
        amount_paise=order.amount_paise,
        amount_paid_paise=order.amount_paid_paise,
        gateway_status=order.gateway_status,
        is_provisional=order.is_provisional,
        paid_at=order.paid_at,
        currency=order.currency,
        source=order.source,
    )


def _payment_snapshot(payment: Payment) -> PaymentSnapshot:
    return PaymentSnapshot(
        status=payment.status,
        amount_paise=payment.amount_paise,
    )


def _payment_snapshots(payments: list[Payment]) -> list[PaymentSnapshot]:
    return [_payment_snapshot(payment) for payment in payments]


def _apply_order_update(order: Order, update: Any) -> None:
    order.gateway_status = update.gateway_status
    order.amount_paid_paise = update.amount_paid_paise
    order.paid_at = update.paid_at

    # Never change is_provisional here.
    # Only order.paid is allowed to correct a provisional order.


def _apply_payment_transition(payment: Payment, decision: Any) -> None:
    payment.status = decision.new_status

    for field_name, timestamp in decision.timestamp_updates.items():
        if field_name in {
            "authorized_at",
            "captured_at",
            "failed_at",
        }:
            setattr(payment, field_name, timestamp)


def _process_payment_event(
    db: Session,
    merchant_id: uuid.UUID,
    event: PaymentEvent,
) -> ApplyOutcome:
    block = _payment_block(event)

    gateway_payment_id = _required_string(block.get("id"), "payment.id")
    gateway_order_id = _required_string(block.get("order_id"), "payment.order_id")
    amount = _required_amount(block.get("amount_paise"), "payment.amount_paise")
    currency = _required_string(block.get("currency"), "payment.currency")

    expected = {
        "payment.authorized": (PaymentStatus.AUTHORIZED, "authorized"),
        "payment.captured": (PaymentStatus.CAPTURED, "captured"),
        "payment.failed": (PaymentStatus.FAILED, "failed"),
    }

    if event.event_type not in expected:
        raise UnsupportedEventTypeError("unsupported payment event")

    incoming, expected_gateway_status = expected[event.event_type]

    if block.get("status") != expected_gateway_status:
        raise InvalidEventPayloadError("payment status does not match event type")

    order = _locked_order(db, merchant_id, event, gateway_order_id)

    if order.razorpay_order_id != gateway_order_id:
        raise DataMismatchError("payment order id differs from stored order")

    check_order_identity(
        order_source=order.source,
        order_currency=order.currency,
        incoming_source=event.source,
        incoming_currency=currency,
    )

    payments = _locked_payments(db, merchant_id, order)
    payment = _find_payment_by_gateway_id(payments, gateway_payment_id)

    if payment is not None:
        check_payment_identity(
            stored_source=payment.source,
            stored_amount_paise=payment.amount_paise,
            stored_currency=payment.currency,
            stored_order_pk=payment.order_id,
            incoming_source=event.source,
            incoming_amount_paise=amount,
            incoming_currency=currency,
            locked_order_pk=order.id,
        )
    else:
        payment = Payment(
            merchant_id=merchant_id,
            order_id=order.id,
            source=event.source,
            razorpay_payment_id=gateway_payment_id,
            method=_payment_method(block.get("method")),
            status=PaymentStatus.CREATED,
            amount_paise=amount,
            currency=currency,
            bank=block.get("bank"),
            card_network=block.get("card_network"),
            card_last4=block.get("card_last4"),
            vpa_masked=block.get("vpa_masked"),
        )
        db.add(payment)
        db.flush()
        payments.append(payment)

    decision = decide_payment_transition(
        payment.status,
        authorized_at=payment.authorized_at,
        captured_at=payment.captured_at,
        failed_at=payment.failed_at,
        incoming=incoming,
        event_time=_event_time(event),
    )

    _apply_payment_transition(payment, decision)

    event.payment_id = payment.id
    event.order_id = order.id
    event.is_out_of_order = decision.out_of_order

    error = block.get("error")
    if isinstance(error, dict):
        payment.error_code = error.get("code")
        payment.error_source = error.get("source")
        payment.error_step = error.get("step")
        payment.error_reason = error.get("reason")

    db.flush()

    update = plan_order_update(
        _order_snapshot(order),
        _payment_snapshots(payments),
        trigger_time=_event_time(event),
    )
    _apply_order_update(order, update)

    if update.needs_review:
        _audit_event(
            db,
            merchant_id,
            event,
            "payment_state.review_required",
            entity_type="order",
            entity_id=order.id,
            details={"reason": update.review_reason},
        )

    return decision.outcome


def _process_order_paid(
    db: Session,
    merchant_id: uuid.UUID,
    event: PaymentEvent,
) -> ApplyOutcome:
    block = _order_block(event)

    gateway_order_id = _required_string(block.get("id"), "order.id")
    amount = _required_amount(block.get("amount_paise"), "order.amount_paise")
    amount_paid = _required_amount(
        block.get("amount_paid_paise"),
        "order.amount_paid_paise",
    )
    currency = _required_string(block.get("currency"), "order.currency")

    if block.get("status") != "paid":
        raise InvalidEventPayloadError("invalid order.paid status")

    order = db.scalar(
        select(Order)
        .where(
            Order.merchant_id == merchant_id,
            Order.razorpay_order_id == gateway_order_id,
        )
        .with_for_update()
    )

    if order is not None and event.order_id is not None:
        if event.order_id != order.id:
            raise DataMismatchError("event order reference mismatch")

    if order is not None:
        payments = _locked_payments(db, merchant_id, order)
        snapshots = _payment_snapshots(payments)
        order_snapshot = _order_snapshot(order)
    else:
        payments = []
        snapshots = []
        order_snapshot = None

    plan = plan_order_paid(
        order_snapshot,
        snapshots,
        event_source=event.source,
        payload_amount_paise=amount,
        payload_paid_paise=amount_paid,
        currency=currency,
        trigger_time=_event_time(event),
    )

    if plan.action.value == "create":
        order = Order(
            merchant_id=merchant_id,
            source=event.source,
            kind=OrderKind.ONE_TIME,
            razorpay_order_id=gateway_order_id,
            amount_paise=plan.amount_paise,
            amount_paid_paise=plan.amount_paid_paise,
            currency=currency,
            gateway_status=plan.gateway_status,
            is_provisional=False,
            paid_at=plan.paid_at,
        )
        db.add(order)
        db.flush()
    else:
        order.amount_paise = plan.amount_paise
        order.amount_paid_paise = plan.amount_paid_paise
        order.gateway_status = plan.gateway_status
        order.paid_at = plan.paid_at
        order.is_provisional = plan.is_provisional

    event.order_id = order.id

    payment_block = event.payload.get("payment")
    if isinstance(payment_block, dict):
        gateway_payment_id = payment_block.get("id")
        if isinstance(gateway_payment_id, str):
            linked_payment = db.scalar(
                select(Payment).where(
                    Payment.merchant_id == merchant_id,
                    Payment.order_id == order.id,
                    Payment.razorpay_payment_id == gateway_payment_id,
                )
            )
            if linked_payment is not None:
                event.payment_id = linked_payment.id

    _audit_event(
        db,
        merchant_id,
        event,
        "order.paid.applied",
        entity_type="order",
        entity_id=order.id,
        details={
            "amount_paise": plan.amount_paise,
            "amount_paid_paise": plan.amount_paid_paise,
            "is_provisional": plan.is_provisional,
        },
    )

    if plan.action.value == "noop":
        return ApplyOutcome.NOOP

    return ApplyOutcome.APPLIED


def _process_refund(
    db: Session,
    merchant_id: uuid.UUID,
    event: PaymentEvent,
) -> ApplyOutcome:
    block = _refund_block(event)

    refund_id = _required_string(block.get("id"), "refund.id")
    gateway_payment_id = _required_string(
        block.get("payment_id"),
        "refund.payment_id",
    )
    refund_amount = _required_amount(
        block.get("amount_paise"),
        "refund.amount_paise",
    )

    if block.get("status") not in (None, "processed"):
        raise InvalidEventPayloadError("invalid refund.status")

    payment = db.scalar(
        select(Payment)
        .where(
            Payment.merchant_id == merchant_id,
            Payment.razorpay_payment_id == gateway_payment_id,
        )
        .with_for_update()
    )

    if payment is None:
        raise PaymentNotFoundError("refund payment not found")

    if payment.source != event.source:
        raise SourceMismatchError("refund source mismatch")

    refund_currency = block.get("currency")
    if refund_currency is not None and refund_currency != payment.currency:
        raise DataMismatchError("refund currency mismatch")

    order = db.scalar(
        select(Order)
        .where(
            Order.id == payment.order_id,
            Order.merchant_id == merchant_id,
        )
        .with_for_update()
    )

    if order is None:
        raise PaymentNotFoundError("refund order not found")

    event.order_id = order.id
    event.payment_id = payment.id

    existing_events = db.scalars(
        select(PaymentEvent).where(
            PaymentEvent.merchant_id == merchant_id,
            PaymentEvent.event_type == "refund.processed",
            PaymentEvent.id != event.id,
        )
    ).all()

    related_events: list[RefundEventRecord] = []

    for previous in existing_events:
        previous_payload = previous.payload
        if not isinstance(previous_payload, dict):
            continue

        previous_refund = previous_payload.get("refund")
        if not isinstance(previous_refund, dict):
            continue

        previous_id = previous_refund.get("id")
        previous_payment_id = previous_refund.get("payment_id")
        previous_amount = previous_refund.get("amount_paise")

        if not isinstance(previous_id, str):
            continue
        if not isinstance(previous_payment_id, str):
            continue
        if isinstance(previous_amount, bool) or not isinstance(previous_amount, int):
            continue

        related_events.append(
            RefundEventRecord(
                event_pk=previous.id,
                refund_id=previous_id,
                razorpay_payment_id=previous_payment_id,
                amount_paise=previous_amount,
                processing_status=previous.processing_status,
            )
        )

    plan = plan_refund(
        razorpay_payment_id=gateway_payment_id,
        payment_amount_paise=payment.amount_paise,
        payment_status=payment.status,
        refund_id=refund_id,
        refund_amount_paise=refund_amount,
        related_events=related_events,
    )

    if plan.action.value == "duplicate":
        _audit_event(
            db,
            merchant_id,
            event,
            "refund.duplicate_ignored",
            entity_type="payment",
            entity_id=payment.id,
            details={"refund_id": refund_id},
        )
        return ApplyOutcome.DUPLICATE_REFUND_IGNORED

    payment.amount_refunded_paise = plan.refund_total_paise
    payment.status = plan.new_status

    _audit_event(
        db,
        merchant_id,
        event,
        "refund.applied",
        entity_type="payment",
        entity_id=payment.id,
        details={
            "refund_id": refund_id,
            "refund_amount_paise": refund_amount,
            "total_refunded_paise": plan.refund_total_paise,
        },
    )

    return ApplyOutcome.APPLIED


def apply_event(
    db: Session,
    merchant_id: uuid.UUID,
    event_pk: uuid.UUID,
) -> ApplyOutcome:
    """Apply one stored event inside the caller's transaction.

    This function deliberately does not commit or roll back.
    """

    event = db.scalar(
        select(PaymentEvent)
        .where(
            PaymentEvent.id == event_pk,
            PaymentEvent.merchant_id == merchant_id,
        )
        .with_for_update()
    )

    if event is None:
        raise EventNotFoundError("event not found")

    if event.processing_status == EventProcessingStatus.PROCESSED:
        return ApplyOutcome.ALREADY_FINAL

    if event.processing_status == EventProcessingStatus.IGNORED:
        return ApplyOutcome.ALREADY_FINAL

    if event.processing_status == EventProcessingStatus.FAILED:
        error = event.processing_error or ""

        # Only retry failures explicitly classified as retryable.
        if not error.startswith("processing: "):
            return ApplyOutcome.ALREADY_FINAL

        error_name = error.removeprefix("processing: ").strip()
        if error_name not in RETRYABLE_ERROR_NAMES:
            return ApplyOutcome.ALREADY_FINAL

    if event.event_type in {
        "payment.authorized",
        "payment.captured",
        "payment.failed",
    }:
        outcome = _process_payment_event(db, merchant_id, event)

    elif event.event_type == "order.paid":
        outcome = _process_order_paid(db, merchant_id, event)

    elif event.event_type == "refund.processed":
        outcome = _process_refund(db, merchant_id, event)

    else:
        raise UnsupportedEventTypeError("unsupported event type")

    event.processing_status = (
        EventProcessingStatus.IGNORED
        if outcome == ApplyOutcome.DUPLICATE_REFUND_IGNORED
        else EventProcessingStatus.PROCESSED
    )
    event.processed_at = datetime.now(timezone.utc)
    event.processing_error = None

    db.flush()

    _audit_event(
        db,
        merchant_id,
        event,
        "payment_event.processed",
        entity_type="payment_event",
        entity_id=event.id,
        details={"outcome": outcome.value},
    )

    return outcome
