import uuid
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import TimestampMixin, uuid_pk

if TYPE_CHECKING:
    from app.models.customer import Customer


class Merchant(TimestampMixin, Base):
    """A business using the platform. This is the tenant boundary:
    every other table carries a merchant_id so data stays isolated."""

    __tablename__ = "merchants"
    __table_args__ = (UniqueConstraint("email", name="uq_merchants_email"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    business_name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Per-merchant Razorpay settings (test mode only). The webhook secret is
    # stored server-side and must never be returned by any API response.
    razorpay_key_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    razorpay_webhook_secret: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )

    customers: Mapped[list["Customer"]] = relationship(
        back_populates="merchant", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Merchant {self.email}>"