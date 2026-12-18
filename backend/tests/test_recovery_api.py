import uuid

from app.models.enums import ActionType, RiskLevel
from app.models.investigation import FailureCategory, Investigation
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.recommendation import Recommendation, RecommendationStatus


def create_merchant(client):
    response = client.post(
        "/api/auth/register",
        json={
            "business_name": "Recovery API Test",
            "email": f"{uuid.uuid4().hex}@test-demo.in",
            "password": "correct horse battery",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return body["merchant"]["id"], body["access_token"]


def create_recommendation(db_session, merchant_id, requires_approval=False):
    merchant_uuid = uuid.UUID(merchant_id)

    order = Order(
        merchant_id=merchant_uuid,
        amount_paise=10000,
        amount_paid_paise=0,
    )
    db_session.add(order)
    db_session.flush()

    investigation = Investigation(
        merchant_id=merchant_uuid,
        order_id=order.id,
        failure_category=FailureCategory.CAPTURED_ORDER_UNPAID,
        risk_level=RiskLevel.CRITICAL,
        confidence_pct=95,
        revenue_at_risk_paise=10000,
        root_cause="Test investigation",
        evidence=[],
        timeline=[],
    )
    db_session.add(investigation)
    db_session.flush()

    recommendation = Recommendation(
        merchant_id=merchant_uuid,
        investigation_id=investigation.id,
        order_id=order.id,
        action_type=(
            ActionType.SEND_RETRY_LINK
            if requires_approval
            else ActionType.VERIFY_PAYMENT_STATUS
        ),
        status=(
            RecommendationStatus.PENDING_APPROVAL
            if requires_approval
            else RecommendationStatus.AUTO_APPROVED
        ),
        risk_level=RiskLevel.LOW,
        requires_approval=requires_approval,
        priority_score=50,
        expected_recovery_paise=10000 if requires_approval else 0,
        rule_id="test_rule",
        rationale="API execution test",
        risks=[],
    )
    db_session.add(recommendation)
    db_session.flush()

    return recommendation


def test_recovery_execution_requires_authentication(client, db_session):
    merchant_id, _ = create_merchant(client)
    recommendation = create_recommendation(db_session, merchant_id)

    response = client.post(
        f"/api/recovery/recommendations/{recommendation.id}/execute",
        headers={"Idempotency-Key": "api-auth-test"},
    )

    assert response.status_code == 401


def test_pending_recommendation_execution_is_blocked(client, db_session):
    merchant_id, token = create_merchant(client)
    recommendation = create_recommendation(
        db_session, merchant_id, requires_approval=True
    )

    response = client.post(
        f"/api/recovery/recommendations/{recommendation.id}/execute",
        headers={
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": "api-pending-test",
        },
    )

    assert response.status_code == 409
    assert "approved" in response.json()["detail"].lower()


def test_auto_approved_recommendation_executes_in_simulation(
    client, db_session
):
    merchant_id, token = create_merchant(client)
    recommendation = create_recommendation(db_session, merchant_id)

    response = client.post(
        f"/api/recovery/recommendations/{recommendation.id}/execute",
        headers={
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": "api-simulation-test",
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()

    assert body["recommendation_id"] == str(recommendation.id)
    assert body["action_type"] == "verify_payment_status"
    assert body["status"] == "succeeded"
    assert body["simulated"] is True
    assert body["verification_status"] == "not_verified"
    assert body["recovered_amount_paise"] == 0
    assert body["result"]["real_money_moved"] is False
    assert body["result"]["external_service_called"] is False
