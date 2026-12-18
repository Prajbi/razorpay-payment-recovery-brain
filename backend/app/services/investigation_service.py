"""Database service for creating and updating payment investigations."""

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.investigation import Investigation, InvestigationStatus
from app.models.order import Order
from app.models.payment import Payment
from app.services.investigation_rules import classify_payment_failure
from app.services.ai_investigation_service import explain_investigation


def investigate_order(db: Session, order_id: UUID) -> Investigation | None:
    """Investigate an order and create/update its active investigation."""

    order = db.execute(
        select(Order).where(Order.id == order_id)
    ).scalar_one_or_none()

    if order is None:
        return None

    payments = list(
        db.execute(
            select(Payment)
            .where(Payment.order_id == order.id)
            .order_by(Payment.attempt_number.asc(), Payment.created_at.asc())
        ).scalars().all()
    )

    diagnosis = classify_payment_failure(order, payments)

    captured = [p for p in payments if p.status.value == "captured"]
    relevant_payment = captured[-1] if captured else (
        payments[-1] if payments else None
    )

    outstanding = max(0, order.amount_paise - order.amount_paid_paise)
    now = datetime.now(timezone.utc)

    active = db.execute(
        select(Investigation).where(
            Investigation.order_id == order.id,
            Investigation.status.in_([
                InvestigationStatus.OPEN,
                InvestigationStatus.AWAITING_APPROVAL,
            ]),
        )
    ).scalar_one_or_none()

    if active is None:
        active = Investigation(
            merchant_id=order.merchant_id,
            order_id=order.id,
            source=order.source,
            status=InvestigationStatus.OPEN,
        )
        db.add(active)

    evidence = diagnosis["evidence"]

    ai_result = explain_investigation(
        failure_category=diagnosis["failure_category"].value,
        risk_level=diagnosis["risk_level"].value,
        evidence=evidence,
        rule_based_explanation=diagnosis["root_cause"],
    )

    active.payment_id = relevant_payment.id if relevant_payment else None
    active.failure_category = diagnosis["failure_category"]
    active.risk_level = diagnosis["risk_level"]
    active.confidence_pct = diagnosis["confidence_pct"]
    active.root_cause = diagnosis["root_cause"]
    active.revenue_at_risk_paise = outstanding
    active.evidence = [evidence]
    active.timeline = evidence["payments"]

    active.ai_provider = ai_result["provider"]
    active.ai_explanation = ai_result["explanation"]
    active.ai_output = ai_result

    active.investigated_at = now

    db.flush()
    return active
