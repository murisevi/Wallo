"""Bind each renewal to its connection (T3.4) and queue each session once (T3.5)."""

import sqlalchemy as sa
from alembic import op

revision = "d4e5f6a7b8c9"
down_revision = "c3d4e5f6a7b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "bank_oauth_states",
        sa.Column("source_connection_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_bank_oauth_states_source_connection_id_bank_connections"),
        "bank_oauth_states",
        "bank_connections",
        ["source_connection_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        op.f("ix_bank_oauth_states_source_connection_id"),
        "bank_oauth_states",
        ["source_connection_id"],
        unique=False,
    )
    # Nobody knows which connection these were for. They last 15 minutes: the user
    # only has to start again.
    op.execute(
        "UPDATE bank_oauth_states SET status = 'expired' "
        "WHERE operation = 'renew' AND status = 'pending'"
    )

    # Keep the oldest of each session, or the constraint could not be created.
    op.execute(
        """
        UPDATE bank_session_closures AS extra
        SET status = 'closed',
            session_id_ref = NULL,
            next_retry_at = NULL,
            last_error_code = 'DUPLICATE'
        FROM bank_session_closures AS kept
        WHERE extra.session_id_ref = kept.session_id_ref
          AND (extra.created_at, extra.id) > (kept.created_at, kept.id)
        """
    )
    op.create_unique_constraint(
        op.f("uq_bank_session_closures_session_id_ref"),
        "bank_session_closures",
        ["session_id_ref"],
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("uq_bank_session_closures_session_id_ref"),
        "bank_session_closures",
        type_="unique",
    )
    # The previous version does not know this status.
    op.execute(
        "UPDATE bank_oauth_states SET status = 'failed' WHERE status = 'cancelled'"
    )
    op.drop_index(
        op.f("ix_bank_oauth_states_source_connection_id"),
        table_name="bank_oauth_states",
    )
    op.drop_constraint(
        op.f("fk_bank_oauth_states_source_connection_id_bank_connections"),
        "bank_oauth_states",
        type_="foreignkey",
    )
    op.drop_column("bank_oauth_states", "source_connection_id")
