import uuid

from app.models.merchant import Merchant
from app.models.order import Order, MerchantOrderStatus


def create_merchant(client):
    response = client.post(
        "/api/auth/register",
        json={
            "business_name": "Investigation Test",
            "email": f"{uuid.uuid4().hex}@test-demo.in",
            "password": "correct horse battery",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return body["merchant"]["id"], body["access_token"]


def create_order(db_session, merchant_id):
    order = Order(
        merchant_id=uuid.UUID(merchant_id),
        amount_paise=10000,
        amount_paid_paise=0,
        merchant_status=MerchantOrderStatus.PENDING,
    )
    db_session.add(order)
    db_session.flush()
    return order


def test_investigation_requires_authentication(client, db_session):
    _, token = create_merchant(client)
    order = create_order(
        db_session,
        client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).json()["id"],
    )

    response = client.post(
        f"/api/investigations/orders/{order.id}"
    )

    assert response.status_code == 401


def test_investigation_returns_404_for_missing_order(client):
    _, token = create_merchant(client)

    response = client.post(
        f"/api/investigations/orders/{uuid.uuid4()}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 404


def test_merchant_cannot_investigate_another_merchants_order(client, db_session):
    merchant_a, _ = create_merchant(client)
    _, token_b = create_merchant(client)
    order = create_order(db_session, merchant_a)

    response = client.post(
        f"/api/investigations/orders/{order.id}",
        headers={"Authorization": f"Bearer {token_b}"},
    )

    assert response.status_code == 404


def test_merchant_can_investigate_own_order(client, db_session):
    merchant_id, token = create_merchant(client)
    order = create_order(db_session, merchant_id)

    response = client.post(
        f"/api/investigations/orders/{order.id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["order_id"] == str(order.id)
    assert body["failure_category"] == "abandoned_checkout"
    assert body["revenue_at_risk_paise"] == 10000
    assert body["risk_level"] == "low"
