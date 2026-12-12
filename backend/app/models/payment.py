import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import DataSource, TimestampMixin, uuid_pk

if TYPE_CHECKING:
    from app.models.merchant import Merchant
    from app.models.order import Order


def _enum_values(enum_cls: type[enum.Enum]) -> list[str]:
    """Persist enum *values* (e.g. 'upi') rather than member names."""
    return [member.value for member in enum_cls]


class PaymentMethod(str, enum.Enum):
    UPI = "upi"
    CARD = "card"
    NETBANKING = "netbanking"
    WALLET = "wallet"
    EMI = "emi"
    OTHER = "other"


class PaymentStatus(str, enum.Enum):
    """Payment lifecycle, mirroring Razorpay. FAILED is NOT assumed final:
    the system must verify with the gateway before acting on it."""

    CREATED = "created"
    AUTHORIZED = "authorized"
    CAPTURED = "captured"
    FAILED = "failed"
    REFUNDED = "refunded"


class Payment(TimestampMixin, Base):
    """One payment attempt against an order."""

    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint(
            "merchant_id", "razorpay_payment_id", name="uq_payments_merchant_rzp_payment"
        ),
        CheckConstraint("amount_paise > 0", name="ck_payments_amount_positive"),
        CheckConstraint(
            "amount_refunded_paise >= 0 AND amount_refunded_paise <= amount_paise",
            name="ck_payments_refund_within_amount",
        ),
        CheckConstraint("attempt_number >= 1", name="ck_payments_attempt_positive"),
        CheckConstraint("char_length(currency) = 3", name="ck_payments_currency_len"),
        Index("ix_payments_merchant_created", "merchant_id", "created_at"),
        Index("ix_payments_merchant_status", "merchant_id", "status"),
        Index("ix_payments_merchant_method_status", "merchant_id", "method", "status"),
        Index("ix_payments_merchant_source", "merchant_id", "source"),
        Index("ix_payments_order_attempt", "order_id", "attempt_number"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()

    merchant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("merchants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    source: Mapped[DataSource] = mapped_column(
        Enum(
            DataSource,
            native_enum=False,
            length=20,
            values_callable=_enum_values,
            name="payment_source",
        ),
        nullable=False,
        default=DataSource.SIMULATION,
    )

    # Razorpay's payment id (pay_xxx) or a synthetic id for simulated payments.
    razorpay_payment_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 1, 2, 3... our own counter of attempts for the same order.
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    method: Mapped[PaymentMethod] = mapped_column(
        Enum(
            PaymentMethod,
            native_enum=False,
            length=20,
            values_callable=_enum_values,
            name="payment_method",
        ),
        nullable=False,
        default=PaymentMethod.OTHER,
    )
    status: Mapped[PaymentStatus] = mapped_column(
        Enum(
            PaymentStatus,
            native_enum=False,
            length=20,
            values_callable=_enum_values,
            name="payment_status",
        ),
        nullable=False,
        default=PaymentStatus.CREATED,
    )

    # All money is integer paise.
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount_refunded_paise: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")

    # Non-sensitive method details only. Never store full card numbers.
    bank: Mapped[str | None] = mapped_column(String(50), nullable=True)
    card_network: Mapped[str | None] = mapped_column(String(30), nullable=True)
    card_last4: Mapped[str | None] = mapped_column(String(4), nullable=True)
    vpa_masked: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # Gateway-reported failure details (evidence for investigations).
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_source: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_step: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_reason: Mapped[str | None] = mapped_column(String(100), nullable=True)

    authorized_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    captured_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    failed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Last time we confirmed this payment's status directly with the gateway.
    gateway_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    merchant: Mapped["Merchant"] = relationship()
    # Pairs with Order.payments (back_populates="order").
    order: Mapped["Order"] = relationship(back_populates="payments")

    def __repr__(self) -> str:
        return (
            f"<Payment {self.razorpay_payment_id or self.id} "
            f"{self.method.value if self.method else None} "
            f"{self.status.value if self.status else None}>"
        )