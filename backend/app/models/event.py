
import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import DataSource, TimestampMixin, uuid_pk
from app.models.enums import pg_enum

if TYPE_CHECKING:
    from app.models.merchant import Merchant
    from app.models.order import Order
    from app.models.payment import Payment


class EventProcessingStatus(str, enum.Enum):
    RECEIVED = "received"
    PROCESSED = "processed"
    IGNORED = "ignored"
    FAILED = "failed"


class PaymentEvent(TimestampMixin, Base):
    """An inbound gateway event (webhook or simulated).

    Idempotency: UNIQUE(merchant_id, event_id). The processor inserts with
    INSERT ... ON CONFLICT DO NOTHING; if no row is inserted, the event is a
    duplicate and delivery_count is incremented on the existing row.
    """

    __tablename__ = "payment_events"

    __table_args__ = (
        UniqueConstraint(
            "merchant_id",
            "event_id",
            name="uq_payment_events_merchant_event",
        ),
        CheckConstraint(
            "delivery_count >= 1",
            name="ck_payment_events_delivery_count",
        ),
        Index(
            "ix_payment_events_merchant_occurred",
            "merchant_id",
            "occurred_at",
        ),
        Index(
            "ix_payment_events_merchant_rzp_payment",
            "merchant_id",
            "razorpay_payment_id",
        ),
        Index(
            "ix_payment_events_merchant_rzp_order",
            "merchant_id",
            "razorpay_order_id",
        ),
        Index(
            "ix_payment_events_payment_occurred",
            "payment_id",
            "occurred_at",
        ),
        Index(
            "ix_payment_events_merchant_status",
            "merchant_id",
            "processing_status",
        ),
        Index(
            "ix_payment_events_merchant_source",
            "merchant_id",
            "source",
        ),
        Index(
            "uq_payment_events_one_processed_refund",
            "merchant_id",
            text("(payload->'refund'->>'id')"),
            unique=True,
            postgresql_where=text(
                "event_type = 'refund.processed' "
                "AND processing_status = 'processed'"
            ),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()

    merchant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("merchants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Nullable: an out-of-order event can arrive before its payment/order exists.
    # The Razorpay ids below let the processor link it later.
    payment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("payments.id", ondelete="SET NULL"),
        nullable=True,
    )

    order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    source: Mapped[DataSource] = mapped_column(
        pg_enum(DataSource, "event_source", 20),
        nullable=False,
        default=DataSource.SIMULATION,
    )

    # Razorpay's x-razorpay-event-id header (or a synthetic id when simulated).
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)

    event_type: Mapped[str] = mapped_column(String(100), nullable=False)

    razorpay_payment_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )

    razorpay_order_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )

    # When the event happened at the gateway (used to detect out-of-order delivery).
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    delivery_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
    )

    is_out_of_order: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    # True/False for webhooks; NULL for simulated events (no signature exists).
    signature_verified: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
    )

    processing_status: Mapped[EventProcessingStatus] = mapped_column(
        pg_enum(EventProcessingStatus, "event_processing_status", 20),
        nullable=False,
        default=EventProcessingStatus.RECEIVED,
    )

    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    processing_error: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )

    merchant: Mapped["Merchant"] = relationship()
    order: Mapped["Order | None"] = relationship()

    # One-directional on purpose: payment.py is already finalized.
    payment: Mapped["Payment | None"] = relationship()

    def __repr__(self) -> str:
        return f"<PaymentEvent {self.event_id} {self.event_type}>"
