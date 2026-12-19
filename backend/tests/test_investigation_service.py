from app.models.merchant import Merchant
from app.models.order import Order, MerchantOrderStatus
from app.models.payment import Payment, PaymentStatus
from app.models.investigation import Investigation, FailureCategory
from app.services.investigation_service import investigate_order


def make_order(db_session):
    merchant = Merchant(
        business_name="Test Store",
        email="investigation-test@example.com",
        password_hash="test-hash",
    )
    db_session.add(merchant)
    db_session.flush()

    order = Order(
        merchant_id=merchant.id,
        razorpay_order_id="order_investigation_test",
        amount_paise=10000,
        amount_paid_paise=0,
        merchant_status=MerchantOrderStatus.PENDING,
    )
    db_session.add(order)
    db_session.flush()
    return order


def test_investigation_is_created(db_session):
    order = make_order(db_session)
    investigation = investigate_order(db_session, order.id)

    assert investigation is not None
    assert investigation.order_id == order.id
    assert investigation.failure_category == FailureCategory.ABANDONED_CHECKOUT
    assert investigation.revenue_at_risk_paise == 10000


def test_existing_active_investigation_is_updated(db_session):
    order = make_order(db_session)
    first = investigate_order(db_session, order.id)
    second = investigate_order(db_session, order.id)

    investigations = (
        db_session.query(Investigation)
        .filter(Investigation.order_id == order.id)
        .all()
    )

    assert second.id == first.id
    assert len(investigations) == 1


def test_captured_payment_is_classified(db_session):
    order = make_order(db_session)

    payment = Payment(
        merchant_id=order.merchant_id,
        order_id=order.id,
        amount_paise=10000,
        status=PaymentStatus.CAPTURED,
    )
    db_session.add(payment)
    db_session.flush()

    investigation = investigate_order(db_session, order.id)

    assert investigation.failure_category == FailureCategory.CAPTURED_ORDER_UNPAID
    assert investigation.risk_level.value == "critical"
    assert investigation.payment_id == payment.id
