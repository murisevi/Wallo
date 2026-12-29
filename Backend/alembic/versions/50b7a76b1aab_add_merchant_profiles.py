"""Add the profiles of the merchants, and which one each movement has."""

import sqlalchemy as sa
from alembic import op

revision = "50b7a76b1aab"
down_revision = "fcc5c5e0d14d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "merchants",
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("payment_type", sa.String(20), nullable=False),
        sa.Column(
            "category_id",
            sa.Uuid(),
            sa.ForeignKey("categories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("brand", sa.String(80), nullable=True),
        sa.Column("model", sa.String(50), nullable=True),
        sa.Column("prompt_version", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(10), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "next_try_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("unused_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'done', 'unknown', 'failed')",
            name=op.f("ck_merchants_status"),
        ),
    )
    # Empty for the movements that are already stored: app.categories.history fills it.
    op.add_column(
        "transactions", sa.Column("merchant_key", sa.String(100), nullable=True)
    )
    op.create_index(
        op.f("ix_transactions_merchant_key"), "transactions", ["merchant_key"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_transactions_merchant_key"), table_name="transactions")
    op.drop_column("transactions", "merchant_key")
    op.drop_table("merchants")
