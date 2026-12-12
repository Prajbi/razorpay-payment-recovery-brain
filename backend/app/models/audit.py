import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import uuid_pk
from app.models.enums import pg_enum

if TYPE_CHECKING:
    from app.models.merchant import Merchant


class ActorType(str, enum.Enum):
    MERCHANT = "merchant"
    SYSTEM = "system"
    AI = "ai"
    WEBHOOK = "webhook"


class AuditLog(Base):
    """Append-only audit trail. Deliberately has created_at only (no updated_at):
    application code must never update or delete rows."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_merchant_created", "merchant_id", "created_at"),
        Index("ix_audit_logs_merchant_entity", "merchant_id", "entity_type", "entity_id"),
        Index("ix_audit_logs_merchant_action", "merchant_id", "action"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    merchant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("merchants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    actor_type: Mapped[ActorType] = mapped_column(
        pg_enum(ActorType, "audit_actor_type", 20), nullable=False
    )
    # Merchant email, "rules_engine", "claude", "razorpay_webhook", etc.
    actor_id: Mapped[str | None] = mapped_column(String(320), nullable=True)

    # e.g. "recommendation.approved", "event.duplicate_ignored", "action.executed"
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    merchant: Mapped["Merchant"] = relationship()

    def __repr__(self) -> str:
        return f"<AuditLog {self.action} {self.entity_type}>"