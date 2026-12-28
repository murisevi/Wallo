"""Add bank_oauth_states (T3.4) and bank_session_closures (T3.5) tables."""

import sqlalchemy as sa
from alembic import op

revision = "c3d4e5f6a7b8"
down_revision = "b2c3d4e5f6a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bank_oauth_states",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("state_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("session_jti", sa.String(length=64), nullable=False),
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("bank_name", sa.String(length=200), nullable=False),
        sa.Column("bank_country", sa.String(length=2), nullable=False),
        sa.Column("redirect_url", sa.String(length=500), nullable=False),
        sa.Column(
            "operation",
            sa.String(length=20),
            server_default="connect",
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["bank_connections.id"],
            name=op.f("fk_bank_oauth_states_connection_id_bank_connections"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_bank_oauth_states_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bank_oauth_states")),
    )
    op.create_index(
        op.f("ix_bank_oauth_states_connection_id"),
        "bank_oauth_states",
        ["connection_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_bank_oauth_states_state_hash"),
        "bank_oauth_states",
        ["state_hash"],
        unique=True,
    )
    op.create_index(
        op.f("ix_bank_oauth_states_user_id"),
        "bank_oauth_states",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_bank_oauth_states_user_status",
        "bank_oauth_states",
        ["user_id", "status"],
        unique=False,
    )

    op.create_table(
        "bank_session_closures",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("connection_id", sa.Uuid(), nullable=True),
        sa.Column("session_id_ref", sa.String(length=100), nullable=True),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default="5", nullable=False),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error_code", sa.String(length=48), nullable=True),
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
            name=op.f("fk_bank_session_closures_connection_id_bank_connections"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_bank_session_closures_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bank_session_closures")),
    )
    op.create_index(
        op.f("ix_bank_session_closures_connection_id"),
        "bank_session_closures",
        ["connection_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_bank_session_closures_user_id"),
        "bank_session_closures",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_bank_session_closures_status_retry",
        "bank_session_closures",
        ["status", "next_retry_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_bank_session_closures_status_retry", table_name="bank_session_closures"
    )
    op.drop_index(
        op.f("ix_bank_session_closures_user_id"), table_name="bank_session_closures"
    )
    op.drop_index(
        op.f("ix_bank_session_closures_connection_id"),
        table_name="bank_session_closures",
    )
    op.drop_table("bank_session_closures")

    op.drop_index("ix_bank_oauth_states_user_status", table_name="bank_oauth_states")
    op.drop_index(op.f("ix_bank_oauth_states_user_id"), table_name="bank_oauth_states")
    op.drop_index(
        op.f("ix_bank_oauth_states_state_hash"), table_name="bank_oauth_states"
    )
    op.drop_index(
        op.f("ix_bank_oauth_states_connection_id"), table_name="bank_oauth_states"
    )
    op.drop_table("bank_oauth_states")
