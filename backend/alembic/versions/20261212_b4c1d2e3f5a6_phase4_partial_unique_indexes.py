
"""phase 4 partial unique indexes

Revision ID: b4c1d2e3f5a6
Revises: 6a61b540d5dd
Create Date: 2026-12-12 12:00:00

Hand-written: Alembic autogenerate does not reliably detect JSONB expression
indexes, so all three are declared explicitly here.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b4c1d2e3f5a6"
down_revision: Union[str, None] = "6a61b540d5dd"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "uq_investigations_one_active_per_order",
        "investigations",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('open','awaiting_approval')"),
    )

    op.create_index(
        "uq_recommendations_one_active_per_action",
        "recommendations",
        ["investigation_id", "action_type"],
        unique=True,
        postgresql_where=sa.text(
            "status IN ('pending_approval','auto_approved','approved')"
        ),
    )

    op.create_index(
        "uq_payment_events_one_processed_refund",
        "payment_events",
        ["merchant_id", sa.text("(payload->'refund'->>'id')")],
        unique=True,
        postgresql_where=sa.text(
            "event_type = 'refund.processed' AND processing_status = 'processed'"
        ),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_payment_events_one_processed_refund",
        table_name="payment_events",
    )
    op.drop_index(
        "uq_recommendations_one_active_per_action",
        table_name="recommendations",
    )
    op.drop_index(
        "uq_investigations_one_active_per_order",
        table_name="investigations",
    )
