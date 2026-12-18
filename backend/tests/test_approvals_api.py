import uuid

from app.models.approval import ApprovalDecision
from app.models.enums import ActionType, RiskLevel
from app.models.investigation import FailureCategory, Investigation
from app.models.order import Order
from app.models.recommendation import Recommendation, RecommendationStatus


def create_merchant(client):
    response = client.post(
        "/api/auth/register",
        json={
            "business_name": "Approval API Test",
            "email": f"{uuid.uuid4().hex}@test-demo.in",
            "password": "correct horse battery",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return body["merchant"]["id"], body["access_token"]


def create_recommendation(db_session, merchant_id):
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
        failure_category=FailureCategory.ABANDONED_CHECKOUT,
        risk_level=RiskLevel.MEDIUM,
        confidence_pct=90,
        revenue_at_risk_paise=10000,
        root_cause="Customer abandoned checkout",
        evidence=[],
        timeline=[],
    )
    db_session.add(investigation)
    db_session.flush()

    recommendation = Recommendation(
        merchant_id=merchant_uuid,
        investigation_id=investigation.id,
        order_id=order.id,
        action_type=ActionType.SEND_RETRY_LINK,
        status=RecommendationStatus.PENDING_APPROVAL,
        risk_level=RiskLevel.MEDIUM,
        requires_approval=True,
        priority_score=70,
        expected_recovery_paise=10000,
        rule_id="test_approval",
        rationale="Test recommendation",
        risks=[],
    )
    db_session.add(recommendation)
    db_session.flush()

    return recommendation


def test_merchant_can_approve_recommendation(client, db_session):
    merchant_id, token = create_merchant(client)
    recommendation = create_recommendation(db_session, merchant_id)

    response = client.post(
        f"/api/approvals/recommendations/{recommendation.id}",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "decision": "approved",
            "note": "Approved for recovery",
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "approved"
    assert body["recommendation_status"] == "approved"
    assert body["note"] == "Approved for recovery"


def test_merchant_can_reject_recommendation(client, db_session):
    merchant_id, token = create_merchant(client)
    recommendation = create_recommendation(db_session, merchant_id)

    response = client.post(
        f"/api/approvals/recommendations/{recommendation.id}",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "decision": "rejected",
            "note": "Not suitable",
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "rejected"
    assert body["recommendation_status"] == "rejected"


def test_merchant_cannot_decide_another_merchants_recommendation(
    client, db_session
):
    merchant_a, _ = create_merchant(client)
    _, token_b = create_merchant(client)
    recommendation = create_recommendation(db_session, merchant_a)

    response = client.post(
        f"/api/approvals/recommendations/{recommendation.id}",
        headers={"Authorization": f"Bearer {token_b}"},
        json={"decision": "approved"},
    )

    assert response.status_code == 404


def test_approval_requires_authentication(client, db_session):
    merchant_id, _ = create_merchant(client)
    recommendation = create_recommendation(db_session, merchant_id)

    response = client.post(
        f"/api/approvals/recommendations/{recommendation.id}",
        json={"decision": "approved"},
    )

    assert response.status_code == 401


def test_already_decided_recommendation_cannot_be_decided_again(
    client, db_session
):
    merchant_id, token = create_merchant(client)
    recommendation = create_recommendation(db_session, merchant_id)

    first = client.post(
        f"/api/approvals/recommendations/{recommendation.id}",
        headers={"Authorization": f"Bearer {token}"},
        json={"decision": "approved"},
    )
    assert first.status_code == 200

    second = client.post(
        f"/api/approvals/recommendations/{recommendation.id}",
        headers={"Authorization": f"Bearer {token}"},
        json={"decision": "rejected"},
    )

    assert second.status_code == 409
