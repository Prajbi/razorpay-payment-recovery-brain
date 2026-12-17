import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import DataSource, TimestampMixin, uuid_pk

if TYPE_CHECKING:
    from app.models.customer import Customer
    from app.models.merchant import Merchant
    from app.models.payment import Payment


def _enum_values(enum_cls: type[enum.Enum]) -> list[str]:
    """Persist enum *values* (e.g. 'razorpay') rather than member names."""
    return [member.value for member in enum_cls]


class OrderKind(str, enum.Enum):
    ONE_TIME = "one_time"
    SUBSCRIPTION_RENEWAL = "subscription_renewal"


class GatewayOrderStatus(str, enum.Enum):
    """Order status as reported by the gateway (mirrors Razorpay's model)."""

    CREATED = "created"
    ATTEMPTED = "attempted"
    PAID = "paid"


class MerchantOrderStatus(str, enum.Enum):
    """Order status as recorded in the merchant's own system."""

    PENDING = "pending"
    PAID = "paid"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class Order(TimestampMixin, Base):
    """A merchant order that one or more payment attempts try to settle."""

    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint(
            "merchant_id", "razorpay_order_id", name="uq_orders_merchant_rzp_order"
        ),
        CheckConstraint("amount_paise > 0", name="ck_orders_amount_positive"),
        CheckConstraint(
            "amount_paid_paise >= 0", name="ck_orders_amount_paid_non_negative"
        ),
        CheckConstraint("char_length(currency) = 3", name="ck_orders_currency_len"),
        Index("ix_orders_merchant_created", "merchant_id", "created_at"),
        Index("ix_orders_merchant_merchant_status", "merchant_id", "merchant_status"),
        Index("ix_orders_merchant_gateway_status", "merchant_id", "gateway_status"),
        Index("ix_orders_merchant_source", "merchant_id", "source"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()

    merchant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("merchants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Nullable: an abandoned checkout may never have captured customer details.
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("customers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # Set only for synthetic data created by a simulation run.
    simulation_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    source: Mapped[DataSource] = mapped_column(
        Enum(
            DataSource,
            native_enum=False,
            length=20,
            values_callable=_enum_values,
            name="order_source",
        ),
        nullable=False,
        default=DataSource.SIMULATION,
    )
    kind: Mapped[OrderKind] = mapped_column(
        Enum(
            OrderKind,
            native_enum=False,
            length=30,
            values_callable=_enum_values,
            name="order_kind",
        ),
        nullable=False,
        default=OrderKind.ONE_TIME,
    )

    # Razorpay's order id (order_xxx) or a synthetic id for simulated orders.
    razorpay_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The merchant's own reference (receipt / internal order number).
    receipt: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # All money is integer paise.
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount_paid_paise: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")

    gateway_status: Mapped[GatewayOrderStatus] = mapped_column(
        Enum(
            GatewayOrderStatus,
            native_enum=False,
            length=20,
            values_callable=_enum_values,
            name="gateway_order_status",
        ),
        nullable=False,
        default=GatewayOrderStatus.CREATED,
    )
    merchant_status: Mapped[MerchantOrderStatus] = mapped_column(
        Enum(
            MerchantOrderStatus,
            native_enum=False,
            length=20,
            values_callable=_enum_values,
            name="merchant_order_status",
        ),
        nullable=False,
        default=MerchantOrderStatus.PENDING,
    )

    paid_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # True when the order was created before its real amount was known.
    # Only an order.paid event may correct a provisional order.
    is_provisional: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    merchant: Mapped["Merchant"] = relationship()
    customer: Mapped["Customer | None"] = relationship()
    payments: Mapped[list["Payment"]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="Payment.created_at",
    )

    def __repr__(self) -> str:
        return f"<Order {self.razorpay_order_id or self.id} {self.amount_paise}p>"