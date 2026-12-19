"""Deterministic, approval-aware payment recovery recommendations."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.enums import ActionType, RiskLevel, VerificationStatus
from app.models.investigation import FailureCategory, Investigation
from app.models.recommendation import Recommendation, RecommendationStatus


def _decision(investigation: Investigation) -> dict:
    """Return the recommended action and its approval policy."""

    category = investigation.failure_category

    if investigation.verification_status == VerificationStatus.VERIFIED_PAID:
        return {
            "action_type": ActionType.NO_ACTION,
            "rule_id": "verified_payment_no_action",
            "rationale": "Payment is already verified as paid. No recovery action is needed.",
            "requires_approval": False,
            "expected_recovery_paise": 0,
        }

    if category == FailureCategory.MULTIPLE_ATTEMPTS:
        return {
            "action_type": ActionType.REFUND_DUPLICATE,
            "rule_id": "duplicate_capture_refund",
            "rationale": "Multiple captured payments were detected. Review the duplicate payment and approve a refund if confirmed.",
            "requires_approval": True,
            "expected_recovery_paise": 0,
        }

    if category in (
        FailureCategory.CAPTURED_ORDER_UNPAID,
        FailureCategory.STATUS_MISMATCH,
        FailureCategory.UPI_FAILED_LATER_SUCCEEDED,
        FailureCategory.DUPLICATE_WEBHOOK,
        FailureCategory.OUT_OF_ORDER_EVENTS,
        FailureCategory.DELAYED_CONFIRMATION,
    ):
        return {
            "action_type": ActionType.VERIFY_PAYMENT_STATUS,
            "rule_id": "verify_gateway_payment",
            "rationale": "Payment events and order state may be inconsistent. Verify the final payment status before taking recovery action.",
            "requires_approval": False,
            "expected_recovery_paise": 0,
        }

    if category == FailureCategory.ABANDONED_CHECKOUT:
        return {
            "action_type": ActionType.SEND_RETRY_LINK,
            "rule_id": "abandoned_checkout_retry",
            "rationale": "The order has no recorded payment attempt. A retry link may help the customer complete checkout.",
            "requires_approval": True,
            "expected_recovery_paise": investigation.revenue_at_risk_paise,
        }

    if category == FailureCategory.CARD_DECLINED:
        return {
            "action_type": ActionType.SUGGEST_ALTERNATIVE_METHOD,
            "rule_id": "card_decline_alternative",
            "rationale": "The card payment was declined. Suggest another payment method instead of repeatedly retrying the same card.",
            "requires_approval": True,
            "expected_recovery_paise": investigation.revenue_at_risk_paise,
        }

    if category == FailureCategory.SUBSCRIPTION_RENEWAL_FAILED:
        return {
            "action_type": ActionType.RETRY_SUBSCRIPTION,
            "rule_id": "subscription_renewal_retry",
            "rationale": "The subscription renewal failed. Review the failure and approve a renewal retry.",
            "requires_approval": True,
            "expected_recovery_paise": investigation.revenue_at_risk_paise,
        }

    if category == FailureCategory.GENUINE_FAILURE:
        return {
            "action_type": ActionType.SUGGEST_ALTERNATIVE_METHOD,
            "rule_id": "genuine_failure_alternative",
            "rationale": "The payment attempt failed. Suggest an alternative payment method after reviewing the failure details.",
            "requires_approval": True,
            "expected_recovery_paise": investigation.revenue_at_risk_paise,
        }

    return {
        "action_type": ActionType.VERIFY_PAYMENT_STATUS,
        "rule_id": "unknown_state_verification",
        "rationale": "The payment state does not match a known failure pattern. Verify the gateway status before taking action.",
        "requires_approval": False,
        "expected_recovery_paise": 0,
    }


def _priority(risk: RiskLevel, confidence: int) -> int:
    """Calculate a bounded priority score from risk and diagnosis confidence."""

    risk_score = {
        RiskLevel.LOW: 20,
        RiskLevel.MEDIUM: 40,
        RiskLevel.HIGH: 65,
        RiskLevel.CRITICAL: 80,
    }[risk]

    return min(100, risk_score + confidence // 5)


def generate_recommendations(
    db: Session,
    investigation_id: UUID,
) -> list[Recommendation] | None:
    """Create or update the active recommendation for an investigation.

    This function only records recommendations. It never executes actions.
    """

    investigation = db.scalar(
        select(Investigation).where(Investigation.id == investigation_id)
    )

    if investigation is None:
        return None

    decision = _decision(investigation)

    active_recommendations = list(
        db.scalars(
            select(Recommendation).where(
                Recommendation.investigation_id == investigation.id,
                Recommendation.status.in_([
                    RecommendationStatus.PENDING_APPROVAL,
                    RecommendationStatus.AUTO_APPROVED,
                    RecommendationStatus.APPROVED,
                ]),
            )
        ).all()
    )

    # Expire recommendations that no longer match the current diagnosis.
    matching = None
    for recommendation in active_recommendations:
        if recommendation.action_type == decision["action_type"] and matching is None:
            matching = recommendation
        else:
            recommendation.status = RecommendationStatus.EXPIRED

    status = (
        RecommendationStatus.PENDING_APPROVAL
        if decision["requires_approval"]
        else RecommendationStatus.AUTO_APPROVED
    )

    if matching is None:
        matching = Recommendation(
            merchant_id=investigation.merchant_id,
            investigation_id=investigation.id,
            order_id=investigation.order_id,
            action_type=decision["action_type"],
            status=status,
            risk_level=investigation.risk_level,
            requires_approval=decision["requires_approval"],
            priority_score=_priority(
                investigation.risk_level,
                investigation.confidence_pct,
            ),
            expected_recovery_paise=decision["expected_recovery_paise"],
            rule_id=decision["rule_id"],
            rationale=decision["rationale"],
            risks=[],
        )
        db.add(matching)
    else:
        matching.status = status
        matching.risk_level = investigation.risk_level
        matching.requires_approval = decision["requires_approval"]
        matching.priority_score = _priority(
            investigation.risk_level,
            investigation.confidence_pct,
        )
        matching.expected_recovery_paise = decision["expected_recovery_paise"]
        matching.rule_id = decision["rule_id"]
        matching.rationale = decision["rationale"]

    db.flush()
    return [matching]
