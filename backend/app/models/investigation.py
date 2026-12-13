
import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import DataSource, TimestampMixin, uuid_pk
from app.models.enums import RiskLevel, VerificationStatus, pg_enum

if TYPE_CHECKING:
    from app.models.merchant import Merchant
    from app.models.order import Order
    from app.models.payment import Payment
    from app.models.recommendation import Recommendation


class FailureCategory(str, enum.Enum):
    UPI_FAILED_LATER_SUCCEEDED = "upi_failed_later_succeeded"
    CARD_DECLINED = "card_declined"
    ABANDONED_CHECKOUT = "abandoned_checkout"
    CAPTURED_ORDER_UNPAID = "captured_order_unpaid"
    DUPLICATE_WEBHOOK = "duplicate_webhook"
    OUT_OF_ORDER_EVENTS = "out_of_order_events"
    SUBSCRIPTION_RENEWAL_FAILED = "subscription_renewal_failed"
    MULTIPLE_ATTEMPTS = "multiple_attempts"
    DELAYED_CONFIRMATION = "delayed_confirmation"
    STATUS_MISMATCH = "status_mismatch"
    GENUINE_FAILURE = "genuine_failure"
    UNKNOWN = "unknown"


class InvestigationStatus(str, enum.Enum):
    OPEN = "open"
    AWAITING_APPROVAL = "awaiting_approval"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


class Investigation(TimestampMixin, Base):
    """A diagnosis of one problematic order/payment. The category, risk and
    revenue-at-risk come from deterministic rules; the AI only fills the
    explanation fields (ai_*), grounded in the evidence."""

    __tablename__ = "investigations"

    __table_args__ = (
        CheckConstraint(
            "confidence_pct >= 0 AND confidence_pct <= 100",
            name="ck_investigations_confidence_range",
        ),
        CheckConstraint(
            "revenue_at_risk_paise >= 0",
            name="ck_investigations_risk_non_negative",
        ),
        Index("ix_investigations_merchant_created", "merchant_id", "created_at"),
        Index("ix_investigations_merchant_status", "merchant_id", "status"),
        Index("ix_investigations_merchant_category", "merchant_id", "failure_category"),
        Index("ix_investigations_merchant_source", "merchant_id", "source"),
        Index("ix_investigations_merchant_risk", "merchant_id", "risk_level"),

        # At most one ACTIVE investigation per order.
        # Resolved/dismissed investigations are unlimited.
        Index(
            "uq_investigations_one_active_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status IN ('open','awaiting_approval')"),
        ),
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

    # The specific payment at the centre of the issue (NULL for abandoned checkouts).
    payment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("payments.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    source: Mapped[DataSource] = mapped_column(
        pg_enum(DataSource, "investigation_source", 20),
        nullable=False,
        default=DataSource.SIMULATION,
    )

    status: Mapped[InvestigationStatus] = mapped_column(
        pg_enum(InvestigationStatus, "investigation_status", 30),
        nullable=False,
        default=InvestigationStatus.OPEN,
    )

    failure_category: Mapped[FailureCategory] = mapped_column(
        pg_enum(FailureCategory, "failure_category", 40),
        nullable=False,
        default=FailureCategory.UNKNOWN,
    )

    risk_level: Mapped[RiskLevel] = mapped_column(
        pg_enum(RiskLevel, "investigation_risk_level", 20),
        nullable=False,
        default=RiskLevel.MEDIUM,
    )

    verification_status: Mapped[VerificationStatus] = mapped_column(
        pg_enum(VerificationStatus, "investigation_verification_status", 30),
        nullable=False,
        default=VerificationStatus.NOT_VERIFIED,
    )

    revenue_at_risk_paise: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )

    # Integer 0-100 (no floats).
    confidence_pct: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    root_cause: Mapped[str | None] = mapped_column(Text, nullable=True)

    # List of facts quoted from stored data.
    evidence: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)

    # Ordered payment timeline built from events/payments.
    timeline: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)

    # AI explanation layer (explanation only, never decisions).
    ai_provider: Mapped[str] = mapped_column(
        String(30), nullable=False, default="rule_based"
    )

    ai_explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_output: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    investigated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    merchant: Mapped["Merchant"] = relationship()
    order: Mapped["Order"] = relationship()
    payment: Mapped["Payment | None"] = relationship()

    recommendations: Mapped[list["Recommendation"]] = relationship(
        back_populates="investigation",
        cascade="all, delete-orphan",
        order_by="Recommendation.priority_score.desc()",
    )

    def __repr__(self) -> str:
        return (
            f"<Investigation {self.id} "
            f"{self.failure_category.value if self.failure_category else None}>"
        )
