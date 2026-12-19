"""Deterministic payment-failure classification rules."""

from typing import Any, Iterable

from app.models.enums import RiskLevel
from app.models.investigation import FailureCategory
from app.models.order import GatewayOrderStatus, MerchantOrderStatus
from app.models.payment import PaymentMethod, PaymentStatus


def classify_payment_failure(order: Any, payments: Iterable[Any]) -> dict[str, Any]:
    attempts = list(payments)
    captured = [p for p in attempts if p.status == PaymentStatus.CAPTURED]
    failed = [p for p in attempts if p.status == PaymentStatus.FAILED]

    evidence = {
        "order_id": str(order.id),
        "gateway_order_status": order.gateway_status.value,
        "merchant_order_status": order.merchant_status.value,
        "order_amount_paise": order.amount_paise,
        "amount_paid_paise": order.amount_paid_paise,
        "payment_attempt_count": len(attempts),
        "captured_payment_count": len(captured),
        "failed_payment_count": len(failed),
        "payments": [
            {
                "payment_id": str(p.id),
                "status": p.status.value,
                "method": p.method.value,
                "amount_paise": p.amount_paise,
                "error_code": p.error_code,
                "error_description": p.error_description,
                "error_reason": p.error_reason,
                "attempt_number": p.attempt_number,
            }
            for p in attempts
        ],
    }

    def result(category, risk, confidence, cause):
        return {
            "failure_category": category,
            "risk_level": risk,
            "confidence_pct": confidence,
            "root_cause": cause,
            "evidence": evidence,
        }

    if len(captured) > 1:
        return result(FailureCategory.MULTIPLE_ATTEMPTS, RiskLevel.CRITICAL, 95,
                      "Multiple payment attempts were captured.")

    if captured and order.merchant_status != MerchantOrderStatus.PAID:
        return result(FailureCategory.CAPTURED_ORDER_UNPAID, RiskLevel.CRITICAL, 98,
                      "Payment captured but merchant order remains unpaid.")

    if captured and any(p.method == PaymentMethod.UPI for p in failed):
        return result(FailureCategory.UPI_FAILED_LATER_SUCCEEDED, RiskLevel.MEDIUM, 94,
                      "A UPI attempt failed before a later payment succeeded.")

    if (order.gateway_status == GatewayOrderStatus.PAID
            and order.merchant_status != MerchantOrderStatus.PAID):
        return result(FailureCategory.STATUS_MISMATCH, RiskLevel.HIGH, 95,
                      "Gateway and merchant order statuses disagree.")

    if not attempts and order.gateway_status == GatewayOrderStatus.CREATED:
        return result(FailureCategory.ABANDONED_CHECKOUT, RiskLevel.LOW, 85,
                      "Order was created but no payment attempt was recorded.")

    card_failures = [p for p in failed if p.method == PaymentMethod.CARD]
    if card_failures:
        p = card_failures[-1]
        return result(FailureCategory.CARD_DECLINED, RiskLevel.MEDIUM, 90,
                      p.error_description or p.error_reason or "Card payment failed.")

    if failed:
        p = failed[-1]
        return result(FailureCategory.GENUINE_FAILURE, RiskLevel.MEDIUM, 80,
                      p.error_description or p.error_reason or "Payment attempt failed.")

    return result(FailureCategory.UNKNOWN, RiskLevel.LOW, 40,
                  "Available data does not match a known failure pattern.")
