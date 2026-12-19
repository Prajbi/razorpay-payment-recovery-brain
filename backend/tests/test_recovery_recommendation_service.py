from app.models.merchant import Merchant
from app.models.enums import ActionType, RiskLevel
from app.models.investigation import FailureCategory, Investigation
from app.models.order import Order
from app.models.recommendation import RecommendationStatus
from app.services.recovery_recommendation_service import (
    generate_recommendations,
)


def make_investigation(db_session, category, risk=RiskLevel.MEDIUM):
    merchant = Merchant(
        business_name="Recommendation Test Store",
        email="recommendation-test@example.com",
        password_hash="test-hash",
    )
    db_session.add(merchant)
    db_session.flush()

    order = Order(
        merchant_id=merchant.id,
        razorpay_order_id="order_recommendation_test",
        amount_paise=10000,
        amount_paid_paise=0,
    )
    db_session.add(order)
    db_session.flush()

    investigation = Investigation(
        merchant_id=merchant.id,
        order_id=order.id,
        failure_category=category,
        risk_level=risk,
        confidence_pct=90,
        revenue_at_risk_paise=10000,
        root_cause="Test diagnosis",
        evidence=[],
        timeline=[],
    )
    db_session.add(investigation)
    db_session.flush()
    return investigation


def test_abandoned_checkout_requires_approval(db_session):
    investigation = make_investigation(
        db_session, FailureCategory.ABANDONED_CHECKOUT
    )

    results = generate_recommendations(db_session, investigation.id)

    assert len(results) == 1
    recommendation = results[0]
    assert recommendation.action_type == ActionType.SEND_RETRY_LINK
    assert recommendation.requires_approval is True
    assert recommendation.status == RecommendationStatus.PENDING_APPROVAL
    assert recommendation.expected_recovery_paise == 10000


def test_captured_unpaid_order_recommends_safe_verification(db_session):
    investigation = make_investigation(
        db_session,
        FailureCategory.CAPTURED_ORDER_UNPAID,
        RiskLevel.CRITICAL,
    )

    results = generate_recommendations(db_session, investigation.id)

    recommendation = results[0]
    assert recommendation.action_type == ActionType.VERIFY_PAYMENT_STATUS
    assert recommendation.requires_approval is False
    assert recommendation.status == RecommendationStatus.AUTO_APPROVED
    assert recommendation.expected_recovery_paise == 0


def test_duplicate_capture_refund_requires_approval(db_session):
    investigation = make_investigation(
        db_session, FailureCategory.MULTIPLE_ATTEMPTS, RiskLevel.CRITICAL
    )

    results = generate_recommendations(db_session, investigation.id)

    recommendation = results[0]
    assert recommendation.action_type == ActionType.REFUND_DUPLICATE
    assert recommendation.requires_approval is True
    assert recommendation.status == RecommendationStatus.PENDING_APPROVAL


def test_card_decline_suggests_alternative_method(db_session):
    investigation = make_investigation(
        db_session, FailureCategory.CARD_DECLINED
    )

    recommendation = generate_recommendations(
        db_session, investigation.id
    )[0]

    assert recommendation.action_type == ActionType.SUGGEST_ALTERNATIVE_METHOD
    assert recommendation.requires_approval is True


def test_repeated_generation_does_not_duplicate_active_recommendations(db_session):
    investigation = make_investigation(
        db_session, FailureCategory.ABANDONED_CHECKOUT
    )

    first = generate_recommendations(db_session, investigation.id)[0]
    second = generate_recommendations(db_session, investigation.id)[0]

    assert first.id == second.id


def test_changed_diagnosis_expires_old_recommendation(db_session):
    investigation = make_investigation(
        db_session, FailureCategory.ABANDONED_CHECKOUT
    )

    first = generate_recommendations(db_session, investigation.id)[0]

    investigation.failure_category = FailureCategory.CARD_DECLINED
    second = generate_recommendations(db_session, investigation.id)[0]

    assert second.id != first.id
    assert first.status == RecommendationStatus.EXPIRED
    assert second.action_type == ActionType.SUGGEST_ALTERNATIVE_METHOD


def test_missing_investigation_returns_none(db_session):
    from uuid import uuid4

    assert generate_recommendations(db_session, uuid4()) is None
