import pytest

from app.models.action import ActionStatus
from app.models.approval import Approval, ApprovalDecision
from app.models.base import DataSource
from app.models.enums import ActionType, RiskLevel, VerificationStatus
from app.models.investigation import FailureCategory, Investigation
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.recommendation import (
    Recommendation,
    RecommendationStatus,
)
from app.services.recovery_execution_service import execute_recommendation


def make_recommendation(db_session, requires_approval=False):
    merchant = Merchant(
        business_name="Execution Test Store",
        email=f"execution-test-{__import__("uuid").uuid4()}@example.com",
        password_hash="test-hash",
    )
    db_session.add(merchant)
    db_session.flush()

    order = Order(
        merchant_id=merchant.id,
        razorpay_order_id="order_execution_test",
        amount_paise=10000,
        amount_paid_paise=0,
    )
    db_session.add(order)
    db_session.flush()

    investigation = Investigation(
        merchant_id=merchant.id,
        order_id=order.id,
        failure_category=FailureCategory.ABANDONED_CHECKOUT,
        risk_level=RiskLevel.LOW,
        confidence_pct=90,
        revenue_at_risk_paise=10000,
        root_cause="Test diagnosis",
        evidence=[],
        timeline=[],
    )
    db_session.add(investigation)
    db_session.flush()

    recommendation = Recommendation(
        merchant_id=merchant.id,
        investigation_id=investigation.id,
        order_id=order.id,
        action_type=ActionType.VERIFY_PAYMENT_STATUS
        if not requires_approval
        else ActionType.SEND_RETRY_LINK,
        status=RecommendationStatus.AUTO_APPROVED
        if not requires_approval
        else RecommendationStatus.PENDING_APPROVAL,
        risk_level=RiskLevel.LOW,
        requires_approval=requires_approval,
        priority_score=50,
        expected_recovery_paise=0 if not requires_approval else 10000,
        rule_id="test_rule",
        rationale="Execution test",
        risks=[],
    )
    db_session.add(recommendation)
    db_session.flush()

    return merchant, recommendation


def test_auto_approved_action_executes_in_simulation(db_session):
    merchant, recommendation = make_recommendation(db_session)

    action = execute_recommendation(
        db_session,
        merchant.id,
        recommendation.id,
        "test-auto-approved-001",
    )

    assert action.status == ActionStatus.SUCCEEDED
    assert action.simulated is True
    assert action.source == DataSource.SIMULATION
    assert action.verification_status == VerificationStatus.NOT_VERIFIED
    assert action.recovered_amount_paise == 0
    assert action.result["real_money_moved"] is False
    assert action.result["external_service_called"] is False
    assert recommendation.status == RecommendationStatus.EXECUTED


def test_pending_recommendation_cannot_execute(db_session):
    merchant, recommendation = make_recommendation(
        db_session, requires_approval=True
    )

    with pytest.raises(ValueError, match="approved"):
        execute_recommendation(
            db_session,
            merchant.id,
            recommendation.id,
            "test-pending-001",
        )


def test_approved_sensitive_action_executes(db_session):
    merchant, recommendation = make_recommendation(
        db_session, requires_approval=True
    )
    recommendation.status = RecommendationStatus.APPROVED

    approval = Approval(
        merchant_id=merchant.id,
        recommendation_id=recommendation.id,
        decision=ApprovalDecision.APPROVED,
        decided_by=merchant.email,
        note="Approved for testing",
    )
    db_session.add(approval)
    db_session.flush()

    action = execute_recommendation(
        db_session,
        merchant.id,
        recommendation.id,
        "test-approved-001",
    )

    assert action.status == ActionStatus.SUCCEEDED
    assert action.simulated is True
    assert action.recovered_amount_paise == 0


def test_approved_status_without_approval_record_is_blocked(db_session):
    merchant, recommendation = make_recommendation(
        db_session, requires_approval=True
    )
    recommendation.status = RecommendationStatus.APPROVED

    with pytest.raises(ValueError, match="approval"):
        execute_recommendation(
            db_session,
            merchant.id,
            recommendation.id,
            "test-no-approval-001",
        )


def test_rejected_approval_is_blocked(db_session):
    merchant, recommendation = make_recommendation(
        db_session, requires_approval=True
    )
    recommendation.status = RecommendationStatus.APPROVED

    approval = Approval(
        merchant_id=merchant.id,
        recommendation_id=recommendation.id,
        decision=ApprovalDecision.REJECTED,
        decided_by=merchant.email,
        note="Rejected for testing",
    )
    db_session.add(approval)
    db_session.flush()

    with pytest.raises(ValueError, match="approval"):
        execute_recommendation(
            db_session,
            merchant.id,
            recommendation.id,
            "test-rejected-001",
        )


def test_idempotency_returns_existing_execution(db_session):
    merchant, recommendation = make_recommendation(db_session)

    first = execute_recommendation(
        db_session,
        merchant.id,
        recommendation.id,
        "test-idempotent-001",
    )
    second = execute_recommendation(
        db_session,
        merchant.id,
        recommendation.id,
        "test-idempotent-001",
    )

    assert first.id == second.id


def test_idempotency_key_cannot_be_reused_for_another_recommendation(
    db_session,
):
    merchant, first_recommendation = make_recommendation(db_session)
    _, second_recommendation = make_recommendation(db_session)

    execute_recommendation(
        db_session,
        merchant.id,
        first_recommendation.id,
        "test-reused-key-001",
    )

    with pytest.raises(ValueError, match="another recommendation"):
        execute_recommendation(
            db_session,
            merchant.id,
            second_recommendation.id,
            "test-reused-key-001",
        )


def test_different_key_cannot_execute_same_recommendation_twice(db_session):
    merchant, recommendation = make_recommendation(db_session)

    execute_recommendation(
        db_session,
        merchant.id,
        recommendation.id,
        "test-double-execution-001",
    )

    with pytest.raises(ValueError, match="already has an execution"):
        execute_recommendation(
            db_session,
            merchant.id,
            recommendation.id,
            "test-double-execution-002",
        )


def test_other_merchant_cannot_execute_recommendation(db_session):
    merchant, recommendation = make_recommendation(db_session)

    with pytest.raises(ValueError, match="not found"):
        execute_recommendation(
            db_session,
            merchant_id=__import__("uuid").uuid4(),
            recommendation_id=recommendation.id,
            idempotency_key="test-wrong-merchant-001",
        )


def test_invalid_idempotency_key_is_rejected(db_session):
    merchant, recommendation = make_recommendation(db_session)

    with pytest.raises(ValueError, match="idempotency"):
        execute_recommendation(
            db_session,
            merchant.id,
            recommendation.id,
            " ",
        )
