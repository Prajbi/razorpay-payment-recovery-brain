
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
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import TimestampMixin, uuid_pk
from app.models.enums import ActionType, RiskLevel, pg_enum

if TYPE_CHECKING:
    from app.models.action import RecoveryAction
    from app.models.approval import Approval
    from app.models.investigation import Investigation
    from app.models.merchant import Merchant
    from app.models.order import Order


class RecommendationStatus(str, enum.Enum):
    PENDING_APPROVAL = "pending_approval"
    AUTO_APPROVED = "auto_approved"  # safe, read-only actions (e.g. verify status)
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTED = "executed"
    EXPIRED = "expired"


class Recommendation(TimestampMixin, Base):
    """A recovery action proposed by the deterministic rules engine."""

    __tablename__ = "recommendations"

    __table_args__ = (
        CheckConstraint(
            "priority_score >= 0 AND priority_score <= 100",
            name="ck_recommendations_priority_range",
        ),
        CheckConstraint(
            "expected_recovery_paise >= 0",
            name="ck_recommendations_recovery_non_negative",
        ),
        Index("ix_recommendations_merchant_status", "merchant_id", "status"),
        Index("ix_recommendations_merchant_priority", "merchant_id", "priority_score"),
        Index("ix_recommendations_merchant_created", "merchant_id", "created_at"),

        # At most one ACTIVE recommendation per (investigation, action type).
        Index(
            "uq_recommendations_one_active_per_action",
            "investigation_id",
            "action_type",
            unique=True,
            postgresql_where=text(
                "status IN ('pending_approval','auto_approved','approved')"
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

    investigation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("investigations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    action_type: Mapped[ActionType] = mapped_column(
        pg_enum(ActionType, "recommendation_action_type", 40), nullable=False
    )

    status: Mapped[RecommendationStatus] = mapped_column(
        pg_enum(RecommendationStatus, "recommendation_status", 30),
        nullable=False,
        default=RecommendationStatus.PENDING_APPROVAL,
    )

    risk_level: Mapped[RiskLevel] = mapped_column(
        pg_enum(RiskLevel, "recommendation_risk_level", 20),
        nullable=False,
        default=RiskLevel.MEDIUM,
    )

    # Sensitive actions (refunds, customer messages, retries) always require approval.
    requires_approval: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )

    priority_score: Mapped[int] = mapped_column(Integer, nullable=False, default=50)

    expected_recovery_paise: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )

    # Which deterministic rule produced this.
    rule_id: Mapped[str] = mapped_column(String(100), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    risks: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)

    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    merchant: Mapped["Merchant"] = relationship()
    order: Mapped["Order"] = relationship()

    investigation: Mapped["Investigation"] = relationship(
        back_populates="recommendations"
    )

    approval: Mapped["Approval | None"] = relationship(
        back_populates="recommendation", uselist=False, cascade="all, delete-orphan"
    )

    actions: Mapped[list["RecoveryAction"]] = relationship(
        back_populates="recommendation",
        cascade="all, delete-orphan",
        order_by="RecoveryAction.created_at",
    )

    def __repr__(self) -> str:
        return (
            f"<Recommendation "
            f"{self.action_type.value if self.action_type else None} "
            f"{self.status.value if self.status else None}>"
        )
