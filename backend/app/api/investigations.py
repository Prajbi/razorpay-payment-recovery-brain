from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.api.deps import CurrentMerchant, DbSession
from app.models.order import Order
from app.services.investigation_service import investigate_order
from app.services.recovery_recommendation_service import generate_recommendations

router = APIRouter(prefix="/api/investigations", tags=["investigations"])


@router.post("/orders/{order_id}")
def investigate_order_endpoint(
    order_id: UUID,
    merchant: CurrentMerchant,
    db: DbSession,
):
    order = db.scalar(
        select(Order).where(
            Order.id == order_id,
            Order.merchant_id == merchant.id,
        )
    )

    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        )

    investigation = investigate_order(db, order.id)

    if investigation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Investigation could not be completed.",
        )

    recommendations = generate_recommendations(db, investigation.id)

    db.commit()
    db.refresh(investigation)

    return {
        "id": str(investigation.id),
        "order_id": str(investigation.order_id),
        "status": investigation.status.value,
        "failure_category": investigation.failure_category.value,
        "risk_level": investigation.risk_level.value,
        "confidence_pct": investigation.confidence_pct,
        "root_cause": investigation.root_cause,
        "revenue_at_risk_paise": investigation.revenue_at_risk_paise,
        "evidence": investigation.evidence,
        "timeline": investigation.timeline,
        "recommendations": [
            {
                "id": str(rec.id),
                "action_type": rec.action_type.value,
                "status": rec.status.value,
                "risk_level": rec.risk_level.value,
                "requires_approval": rec.requires_approval,
                "priority_score": rec.priority_score,
                "expected_recovery_paise": rec.expected_recovery_paise,
                "rule_id": rec.rule_id,
                "rationale": rec.rationale,
                "risks": rec.risks,
            }
            for rec in recommendations
        ],
    }
