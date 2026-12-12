import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import TimestampMixin, uuid_pk
from app.models.enums import pg_enum

if TYPE_CHECKING:
    from app.models.merchant import Merchant
    from app.models.recommendation import Recommendation


class ApprovalDecision(str, enum.Enum):
    APPROVED = "approved"
    REJECTED = "rejected"


class Approval(TimestampMixin, Base):
    """A merchant's decision on a recommendation. One decision per
    recommendation (unique constraint), so it cannot be approved twice."""

    __tablename__ = "approvals"
    __table_args__ = (
        UniqueConstraint("recommendation_id", name="uq_approvals_recommendation"),
        Index("ix_approvals_merchant_decided", "merchant_id", "decided_at"),
        Index("ix_approvals_merchant_decision", "merchant_id", "decision"),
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
    )

    decision: Mapped[ApprovalDecision] = mapped_column(
        pg_enum(ApprovalDecision, "approval_decision", 20), nullable=False
    )
    decided_by: Mapped[str] = mapped_column(String(320), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    merchant: Mapped["Merchant"] = relationship()
    recommendation: Mapped["Recommendation"] = relationship(back_populates="approval")

    def __repr__(self) -> str:
        return f"<Approval {self.decision.value if self.decision else None} by {self.decided_by}>"