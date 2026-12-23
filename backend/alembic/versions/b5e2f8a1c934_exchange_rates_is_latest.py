"""exchange_rates.is_latest: keep historical rates from passing as today's

Existing rows stay false because their origin is unknown; the cost is one extra
lookup per currency pair.

Revision ID: b5e2f8a1c934
Revises: a9d3e5b7c1f4
"""

import sqlalchemy as sa
from alembic import op

revision = "b5e2f8a1c934"
down_revision = "a9d3e5b7c1f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "exchange_rates",
        sa.Column("is_latest", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("exchange_rates", "is_latest")
