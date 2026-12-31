"""Store which movements give back the money of a charge."""

import sqlalchemy as sa
from alembic import op

revision = "a7c4e1b9d2f6"
down_revision = "e6f7a8b9c0d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "refunds",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("refund_id", sa.Uuid(), nullable=False),
        sa.Column("charge_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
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
            "status IN ('returned', 'refund', 'rejected')",
            name=op.f("ck_refunds_status"),
        ),
        sa.CheckConstraint(
            "status <> 'returned' OR charge_id IS NOT NULL",
            name=op.f("ck_refunds_returned_has_charge"),
        ),
        sa.CheckConstraint(
            "status <> 'rejected' OR charge_id IS NULL",
            name=op.f("ck_refunds_rejected_has_no_charge"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_refunds_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["refund_id"],
            ["transactions.id"],
            name=op.f("fk_refunds_refund_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["charge_id"],
            ["transactions.id"],
            name=op.f("fk_refunds_charge_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_refunds")),
        sa.UniqueConstraint("refund_id", name=op.f("uq_refunds_refund_id")),
        sa.UniqueConstraint("charge_id", name=op.f("uq_refunds_charge_id")),
    )
    op.create_index(op.f("ix_refunds_user_id"), "refunds", ["user_id"])


def downgrade() -> None:
    op.drop_table("refunds")
