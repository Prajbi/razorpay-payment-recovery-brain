from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, status
from sqlalchemy import select
from app.models.action import RecoveryAction

from app.api.deps import CurrentMerchant, DbSession
from app.services.recovery_execution_service import execute_recommendation

router = APIRouter(prefix="/api/recovery", tags=["recovery"])


@router.get("/actions")
def list_recovery_actions(
    merchant: CurrentMerchant,
    db: DbSession,
):
    actions = db.scalars(
        select(RecoveryAction)
        .where(RecoveryAction.merchant_id == merchant.id)
        .order_by(RecoveryAction.created_at.desc())
    ).all()

    return {
        "total": len(actions),
        "items": [
            {
                "id": str(action.id),
                "recommendation_id": str(action.recommendation_id),
                "order_id": str(action.order_id),
                "payment_id": (
                    str(action.payment_id) if action.payment_id else None
                ),
                "action_type": action.action_type.value,
                "status": action.status.value,
                "simulated": action.simulated,
                "verification_status": action.verification_status.value,
                "recovered_amount_paise": action.recovered_amount_paise,
                "error_message": action.error_message,
                "created_at": action.created_at.isoformat(),
                "completed_at": (
                    action.completed_at.isoformat()
                    if action.completed_at else None
                ),
            }
            for action in actions
        ],
    }


@router.post("/recommendations/{recommendation_id}/execute")
def execute_recommendation_endpoint(
    recommendation_id: UUID,
    merchant: CurrentMerchant,
    db: DbSession,
    idempotency_key: str = Header(
        ...,
        alias="Idempotency-Key",
        min_length=1,
        max_length=128,
    ),
):
    try:
        action = execute_recommendation(
            db=db,
            merchant_id=merchant.id,
            recommendation_id=recommendation_id,
            idempotency_key=idempotency_key,
        )

        db.commit()
        db.refresh(action)

    except ValueError as exc:
        db.rollback()
        message = str(exc)

        if message == "Recommendation not found.":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=message,
            ) from exc

        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=message,
        ) from exc

    return {
        "id": str(action.id),
        "recommendation_id": str(action.recommendation_id),
        "order_id": str(action.order_id),
        "action_type": action.action_type.value,
        "status": action.status.value,
        "simulated": action.simulated,
        "verification_status": action.verification_status.value,
        "recovered_amount_paise": action.recovered_amount_paise,
        "result": action.result,
        "created_at": action.created_at.isoformat(),
        "completed_at": (
            action.completed_at.isoformat()
            if action.completed_at
            else None
        ),
    }
