"""Identify the worker that owns a broker sync, independently of its heartbeat."""

import sqlalchemy as sa
from alembic import op

revision = "f49b3d2c8a61"
down_revision = "c3d9f1a7b2e4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "broker_connections", sa.Column("sync_claim_id", sa.Uuid(), nullable=True)
    )
    # Jobs live in the old process and cannot resume after deployment.
    op.execute(
        "UPDATE broker_connections SET sync_status = 'idle', sync_started_at = NULL "
        "WHERE sync_status = 'running'"
    )


def downgrade() -> None:
    op.drop_column("broker_connections", "sync_claim_id")
