from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.action import ActionStatus, RecoveryAction
from app.models.approval import Approval, ApprovalDecision
from app.models.base import DataSource
from app.models.enums import VerificationStatus
from app.models.recommendation import (
    Recommendation,
    RecommendationStatus,
)


def execute_recommendation(
    db: Session,
    merchant_id: UUID,
    recommendation_id: UUID,
    idempotency_key: str,
) -> RecoveryAction:
    """
    Execute an approved recommendation in simulation mode only.

    No real gateway calls, refunds, retries, or customer messages occur.
    """

    key = idempotency_key.strip()

    if not key or len(key) > 128:
        raise ValueError("A valid idempotency key is required.")

    # Return an existing execution for the same merchant and key.
    existing = db.scalar(
        select(RecoveryAction).where(
            RecoveryAction.merchant_id == merchant_id,
            RecoveryAction.idempotency_key == key,
        )
    )

    if existing is not None:
        if existing.recommendation_id != recommendation_id:
            raise ValueError(
                "This idempotency key belongs to another recommendation."
            )
        return existing

    # Lock the recommendation while checking its execution eligibility.
    recommendation = db.scalar(
        select(Recommendation)
        .where(
            Recommendation.id == recommendation_id,
            Recommendation.merchant_id == merchant_id,
        )
        .with_for_update()
    )

    if recommendation is None:
        raise ValueError("Recommendation not found.")

    # Never execute an already executed recommendation again.
    previous_action = db.scalar(
        select(RecoveryAction).where(
            RecoveryAction.recommendation_id == recommendation.id
        )
    )

    if previous_action is not None:
        raise ValueError("This recommendation already has an execution record.")

    if recommendation.expires_at is not None:
        now = datetime.now(timezone.utc)
        expires_at = recommendation.expires_at

        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)

        if expires_at <= now:
            recommendation.status = RecommendationStatus.EXPIRED
            db.flush()
            raise ValueError("This recommendation has expired.")

    allowed_statuses = {
        RecommendationStatus.AUTO_APPROVED,
        RecommendationStatus.APPROVED,
    }

    if recommendation.status not in allowed_statuses:
        raise ValueError(
            "Recommendation must be approved before execution."
        )

    # Sensitive actions require a recorded approval decision.
    if recommendation.requires_approval:
        approval = db.scalar(
            select(Approval).where(
                Approval.recommendation_id == recommendation.id,
                Approval.merchant_id == merchant_id,
            )
        )

        if approval is None or approval.decision != ApprovalDecision.APPROVED:
            raise ValueError("Merchant approval is required for this action.")

    # Create a simulation record. No external service is contacted.
    action = RecoveryAction(
        merchant_id=merchant_id,
        recommendation_id=recommendation.id,
        order_id=recommendation.order_id,
        payment_id=recommendation.investigation.payment_id,
        source=DataSource.SIMULATION,
        action_type=recommendation.action_type,
        status=ActionStatus.SUCCEEDED,
        simulated=True,
        idempotency_key=key,
        result={
            "mode": "simulation",
            "message": "Simulated execution completed. No external action was performed.",
            "action_type": recommendation.action_type.value,
            "real_money_moved": False,
            "external_service_called": False,
        },
        error_message=None,
        started_at=datetime.now(timezone.utc),
        completed_at=datetime.now(timezone.utc),
        verification_status=VerificationStatus.NOT_VERIFIED,
        recovered_amount_paise=0,
    )

    db.add(action)
    recommendation.status = RecommendationStatus.EXECUTED

    db.flush()

    return action
