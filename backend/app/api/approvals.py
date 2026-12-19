from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import CurrentMerchant, DbSession
from app.models.approval import Approval, ApprovalDecision
from app.models.recommendation import Recommendation, RecommendationStatus

router = APIRouter(prefix="/api/approvals", tags=["approvals"])


class ApprovalRequest(BaseModel):
    decision: ApprovalDecision
    note: str | None = Field(default=None, max_length=1000)


@router.get("")
def list_approvals(merchant: CurrentMerchant, db: DbSession):
    rows = db.execute(
        select(Approval, Recommendation)
        .join(
            Recommendation,
            Approval.recommendation_id == Recommendation.id,
        )
        .where(Approval.merchant_id == merchant.id)
        .order_by(Approval.decided_at.desc())
    ).all()

    return {
        "items": [
            {
                "id": str(approval.id),
                "recommendation_id": str(recommendation.id),
                "action_type": recommendation.action_type.value,
                "decision": approval.decision.value,
                "note": approval.note,
                "decided_at": approval.decided_at.isoformat(),
                "expected_recovery_paise": recommendation.expected_recovery_paise,
                "order_id": str(recommendation.order_id),
            }
            for approval, recommendation in rows
        ]
    }


@router.post("/recommendations/{recommendation_id}")
def decide_recommendation(
    recommendation_id: UUID,
    payload: ApprovalRequest,
    merchant: CurrentMerchant,
    db: DbSession,
):
    recommendation = db.scalar(
        select(Recommendation)
        .where(
            Recommendation.id == recommendation_id,
            Recommendation.merchant_id == merchant.id,
        )
        .with_for_update()
    )

    if recommendation is None:
        raise HTTPException(
            status_code=404,
            detail="Recommendation not found.",
        )

    if recommendation.status != RecommendationStatus.PENDING_APPROVAL:
        raise HTTPException(
            status_code=409,
            detail="Recommendation is not awaiting approval.",
        )

    if not recommendation.requires_approval:
        raise HTTPException(
            status_code=409,
            detail="This recommendation does not require approval.",
        )

    approval = Approval(
        merchant_id=merchant.id,
        recommendation_id=recommendation.id,
        decision=payload.decision,
        decided_by=merchant.id,
        note=payload.note,
    )

    recommendation.status = (
        RecommendationStatus.APPROVED
        if payload.decision == ApprovalDecision.APPROVED
        else RecommendationStatus.REJECTED
    )

    db.add(approval)

    try:
        db.commit()
        db.refresh(approval)
    except Exception:
        db.rollback()
        raise

    return {
        "recommendation_id": str(recommendation.id),
        "decision": approval.decision.value,
        "recommendation_status": recommendation.status.value,
        "note": approval.note,
        "decided_at": approval.decided_at.isoformat(),
    }
