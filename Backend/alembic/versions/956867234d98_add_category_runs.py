"""Add what app.categories.history replaced, to undo it."""

import sqlalchemy as sa
from alembic import op

revision = "956867234d98"
down_revision = "50b7a76b1aab"
branch_labels = None
depends_on = None


def _category(name: str) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.Uuid(),
        sa.ForeignKey("categories.id", ondelete="SET NULL"),
        nullable=True,
    )


def upgrade() -> None:
    op.create_table(
        "category_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "category_run_changes",
        sa.Column(
            "transaction_id",
            sa.Uuid(),
            sa.ForeignKey("transactions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "run_id",
            sa.Integer(),
            sa.ForeignKey("category_runs.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        _category("category_id"),
        sa.Column("categorization_method", sa.String(20), nullable=True),
        sa.Column("confidence_score", sa.Float(), nullable=True),
        _category("suggested_category_id"),
        sa.Column("suggested_confidence_score", sa.Float(), nullable=True),
        sa.Column("suggested_categorization_method", sa.String(20), nullable=True),
        sa.Column("merchant_key", sa.String(100), nullable=True),
        _category("new_category_id"),
        sa.Column("new_method", sa.String(20), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("category_run_changes")
    op.drop_table("category_runs")
