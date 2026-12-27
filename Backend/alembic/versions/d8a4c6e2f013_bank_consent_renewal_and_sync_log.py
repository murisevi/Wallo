"""Recognise an account after renewing its consent, and log every bank sync."""

import sqlalchemy as sa
from alembic import op

revision = "d8a4c6e2f013"
down_revision = "f49b3d2c8a61"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "bank_accounts",
        sa.Column("identification_hash", sa.String(length=255), nullable=True),
    )
    op.create_table(
        "bank_sync_attempts",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("is_attended", sa.Boolean(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.String(length=20), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["bank_connections.id"],
            name=op.f("fk_bank_sync_attempts_connection_id_bank_connections"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bank_sync_attempts")),
    )
    op.create_index(
        "ix_bank_sync_attempts_connection_started",
        "bank_sync_attempts",
        ["connection_id", "started_at"],
    )


def downgrade() -> None:
    op.drop_table("bank_sync_attempts")
    op.drop_column("bank_accounts", "identification_hash")
    # Unknown to the previous version, which would show it as connected anyway.
    op.execute("UPDATE bank_connections SET status = 'active' WHERE status = 'expired'")
