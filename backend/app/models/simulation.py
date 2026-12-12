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
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import TimestampMixin, uuid_pk
from app.models.enums import pg_enum

if TYPE_CHECKING:
    from app.models.merchant import Merchant


class SimulationStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class Simulation(TimestampMixin, Base):
    """One run of the Payment Simulation Laboratory. All data it creates is
    synthetic and tagged source='simulation'."""

    __tablename__ = "simulations"
    __table_args__ = (
        CheckConstraint("scenario_count > 0", name="ck_simulations_scenarios_positive"),
        CheckConstraint(
            "transactions_processed >= 0 AND problems_detected >= 0 "
            "AND revenue_at_risk_paise >= 0 AND recoveries_verified >= 0 "
            "AND recovered_paise >= 0 AND duplicates_prevented >= 0 "
            "AND false_recoveries_prevented >= 0",
            name="ck_simulations_counters_non_negative",
        ),
        Index("ix_simulations_merchant_created", "merchant_id", "created_at"),
        Index("ix_simulations_merchant_status", "merchant_id", "status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    merchant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("merchants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    status: Mapped[SimulationStatus] = mapped_column(
        pg_enum(SimulationStatus, "simulation_status", 20),
        nullable=False,
        default=SimulationStatus.PENDING,
    )
    scenario_count: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    # Fixed seed makes a run reproducible for demos and tests.
    seed: Mapped[int] = mapped_column(Integer, nullable=False, default=42)

    # Result counters (money in integer paise).
    transactions_processed: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    problems_detected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    revenue_at_risk_paise: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    recoveries_verified: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    recovered_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    duplicates_prevented: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    false_recoveries_prevented: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )

    # Before/after snapshots and per-scenario breakdown for the lab UI.
    before_metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    after_metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    merchant: Mapped["Merchant"] = relationship()

    def __repr__(self) -> str:
        return f"<Simulation {self.id} {self.status.value if self.status else None}>"