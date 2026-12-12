import enum

from sqlalchemy import Enum


def pg_enum(enum_cls: type[enum.Enum], name: str, length: int = 30) -> Enum:
    """VARCHAR-backed enum that stores values ('verified_paid'), not names."""
    return Enum(
        enum_cls,
        native_enum=False,
        length=length,
        values_callable=lambda e: [m.value for m in e],
        name=name,
    )


class RiskLevel(str, enum.Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class VerificationStatus(str, enum.Enum):
    """Result of re-checking the final state with the gateway."""

    NOT_VERIFIED = "not_verified"
    PENDING = "pending"
    VERIFIED_PAID = "verified_paid"
    VERIFIED_UNPAID = "verified_unpaid"
    ERROR = "error"


class ActionType(str, enum.Enum):
    VERIFY_PAYMENT_STATUS = "verify_payment_status"
    RECONCILE_ORDER = "reconcile_order"
    SEND_RETRY_LINK = "send_retry_link"
    SUGGEST_ALTERNATIVE_METHOD = "suggest_alternative_method"
    RETRY_SUBSCRIPTION = "retry_subscription"
    NOTIFY_MERCHANT = "notify_merchant"
    REFUND_DUPLICATE = "refund_duplicate"
    NO_ACTION = "no_action"