import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import DataSource, TimestampMixin, uuid_pk
from app.models.enums import ActionType, VerificationStatus, pg_enum

if TYPE_CHECKING:
    from app.models.merchant import Merchant
    from app.models.order import Order
    from app.models.payment import Payment
    from app.models.recommendation import Recommendation


class ActionStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RecoveryAction(TimestampMixin, Base):
    """The execution of an approved recommendation, plus its verification.

    recovered_amount_paise may be > 0 ONLY when verification_status is
    'verified_paid' (enforced by a check constraint), so "recovered revenue"
    always means gateway-verified revenue.
    """

    __tablename__ = "recovery_actions"
    __table_args__ = (
        UniqueConstraint(
            "merchant_id", "idempotency_key", name="uq_recovery_actions_merchant_idem"
        ),
        CheckConstraint(
            "recovered_amount_paise >= 0", name="ck_recovery_actions_recovered_non_negative"
        ),
        CheckConstraint(
            "recovered_amount_paise = 0 OR verification_status = 'verified_paid'",
            name="ck_recovery_actions_recovered_requires_verification",
        ),
        Index("ix_recovery_actions_merchant_status", "merchant_id", "status"),
        Index("ix_recovery_actions_merchant_created", "merchant_id", "created_at"),
        Index("ix_recovery_actions_merchant_source", "merchant_id", "source"),
        Index("ix_recovery_actions_merchant_verification", "merchant_id", "verification_status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    merchant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("merchants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    recommendation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("recommendations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    payment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("payments.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    source: Mapped[DataSource] = mapped_column(
        pg_enum(DataSource, "action_source", 20),
        nullable=False,
        default=DataSource.SIMULATION,
    )
    action_type: Mapped[ActionType] = mapped_column(
        pg_enum(ActionType, "action_action_type", 40), nullable=False
    )
    status: Mapped[ActionStatus] = mapped_column(
        pg_enum(ActionStatus, "action_status", 20),
        nullable=False,
        default=ActionStatus.QUEUED,
    )
    # True when executed against synthetic data (no real money moves).
    simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # Prevents the same action from executing twice (e.g. double-click, retries).
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)

    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    verification_status: Mapped[VerificationStatus] = mapped_column(
        pg_enum(VerificationStatus, "action_verification_status", 30),
        nullable=False,
        default=VerificationStatus.NOT_VERIFIED,
    )
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Integer paise actually recovered, set only after verification.
    recovered_amount_paise: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )

    merchant: Mapped["Merchant"] = relationship()
    order: Mapped["Order"] = relationship()
    payment: Mapped["Payment | None"] = relationship()
    recommendation: Mapped["Recommendation"] = relationship(back_populates="actions")

    def __repr__(self) -> str:
        return f"<RecoveryAction {self.action_type.value if self.action_type else None} {self.status.value if self.status else None}>"