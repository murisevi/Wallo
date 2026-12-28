"""Store the balance of a savings product that the user has corrected."""

import sqlalchemy as sa
from alembic import op

revision = "a9d3e7b5c1f4"
down_revision = "f7c2e9a4d1b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "savings_balances",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("product", sa.String(length=30), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["bank_accounts.id"],
            name=op.f("fk_savings_balances_account_id_bank_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_savings_balances_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "account_id", "product", name=op.f("pk_savings_balances")
        ),
    )
    op.create_index(
        op.f("ix_savings_balances_user_id"), "savings_balances", ["user_id"]
    )


def downgrade() -> None:
    op.drop_table("savings_balances")
