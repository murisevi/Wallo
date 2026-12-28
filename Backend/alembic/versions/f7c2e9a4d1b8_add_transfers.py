"""Store which movements are transfers between accounts of the same user."""

import sqlalchemy as sa
from alembic import op

revision = "f7c2e9a4d1b8"
down_revision = "e5b7d9f1c3a6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "transfers",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("outflow_id", sa.Uuid(), nullable=True),
        sa.Column("inflow_id", sa.Uuid(), nullable=True),
        sa.Column(
            "status", sa.String(length=20), server_default="active", nullable=False
        ),
        sa.Column("reason", sa.String(length=20), nullable=False),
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
        sa.CheckConstraint(
            "outflow_id IS NOT NULL OR inflow_id IS NOT NULL",
            name=op.f("ck_transfers_has_a_half"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'rejected')", name=op.f("ck_transfers_status")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_transfers_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["outflow_id"],
            ["transactions.id"],
            name=op.f("fk_transfers_outflow_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["inflow_id"],
            ["transactions.id"],
            name=op.f("fk_transfers_inflow_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_transfers")),
    )
    op.create_index(op.f("ix_transfers_user_id"), "transfers", ["user_id"])
    not_rejected = sa.text("status <> 'rejected'")
    for half in ("outflow_id", "inflow_id"):
        op.create_index(
            f"uq_transfers_{half}",
            "transfers",
            [half],
            unique=True,
            postgresql_where=not_rejected,
            sqlite_where=not_rejected,
        )


def downgrade() -> None:
    op.drop_table("transfers")
