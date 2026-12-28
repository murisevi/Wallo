"""Add singleton app_bootstrap_state table for atomic one-time owner init (T2.7)."""

import sqlalchemy as sa
from alembic import op

revision = "a1b2c3d4e5f6"
down_revision = "a9d3e7b5c1f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "app_bootstrap_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column(
            "initialized",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("initialized_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("bootstrap_token_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "bootstrap_token_expires_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_app_bootstrap_state_singleton")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_bootstrap_state")),
    )
    # Any installation that already has users starts as initialized = true.
    op.execute(
        sa.text(
            """
            INSERT INTO app_bootstrap_state (id, initialized, initialized_at)
            SELECT
                1,
                EXISTS (SELECT 1 FROM users),
                CASE WHEN EXISTS (SELECT 1 FROM users) THEN now() ELSE NULL END
            """
        )
    )


def downgrade() -> None:
    op.drop_table("app_bootstrap_state")
