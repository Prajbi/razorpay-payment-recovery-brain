from types import SimpleNamespace
from uuid import uuid4

from app.models.enums import RiskLevel
from app.models.investigation import FailureCategory
from app.models.order import GatewayOrderStatus, MerchantOrderStatus
from app.models.payment import PaymentMethod, PaymentStatus
from app.services.investigation_rules import classify_payment_failure


def make_order(gateway=GatewayOrderStatus.CREATED,
               merchant=MerchantOrderStatus.PENDING):
    return SimpleNamespace(
        id=uuid4(),
        gateway_status=gateway,
        merchant_status=merchant,
        amount_paise=10000,
        amount_paid_paise=0,
    )


def make_payment(status, method=PaymentMethod.UPI, attempt=1):
    return SimpleNamespace(
        id=uuid4(),
        status=status,
        method=method,
        amount_paise=10000,
        error_code=None,
        error_description=None,
        error_reason=None,
        attempt_number=attempt,
    )


def test_captured_payment_but_order_unpaid():
    order = make_order(merchant=MerchantOrderStatus.PENDING)
    payment = make_payment(PaymentStatus.CAPTURED)

    result = classify_payment_failure(order, [payment])

    assert result["failure_category"] == FailureCategory.CAPTURED_ORDER_UNPAID
    assert result["risk_level"] == RiskLevel.CRITICAL


def test_multiple_captured_attempts():
    order = make_order(merchant=MerchantOrderStatus.PAID)
    payments = [
        make_payment(PaymentStatus.CAPTURED, attempt=1),
        make_payment(PaymentStatus.CAPTURED, attempt=2),
    ]

    result = classify_payment_failure(order, payments)

    assert result["failure_category"] == FailureCategory.MULTIPLE_ATTEMPTS


def test_upi_failed_then_later_succeeded():
    order = make_order(merchant=MerchantOrderStatus.PAID)
    payments = [
        make_payment(PaymentStatus.FAILED, PaymentMethod.UPI, 1),
        make_payment(PaymentStatus.CAPTURED, PaymentMethod.UPI, 2),
    ]

    result = classify_payment_failure(order, payments)

    assert result["failure_category"] == FailureCategory.UPI_FAILED_LATER_SUCCEEDED


def test_abandoned_checkout():
    order = make_order()

    result = classify_payment_failure(order, [])

    assert result["failure_category"] == FailureCategory.ABANDONED_CHECKOUT


def test_card_decline():
    order = make_order()
    payment = make_payment(PaymentStatus.FAILED, PaymentMethod.CARD)
    payment.error_description = "Insufficient funds"

    result = classify_payment_failure(order, [payment])

    assert result["failure_category"] == FailureCategory.CARD_DECLINED
    assert "Insufficient funds" in result["root_cause"]


def test_unknown_state():
    order = make_order()

    result = classify_payment_failure(order, [])

    assert result["failure_category"] == FailureCategory.ABANDONED_CHECKOUT
