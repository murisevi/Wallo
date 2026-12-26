"""Track the last full bank sync and drop three duplicate indexes.

``idx_bank_accounts_user`` and ``idx_bank_connections_user`` index the same column as
the ``ix_*_user_id`` ones that the models declare, so every write paid for both.
``ix_transactions_user_id`` is the first column of ``idx_transactions_user_date``,
which serves the same queries.

Revision ID: c3d9f1a7b2e4
Revises: aea88ada87db
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c3d9f1a7b2e4"
down_revision = "aea88ada87db"
branch_labels = None
depends_on = None

DUPLICATES = {
    "bank_accounts": ("idx_bank_accounts_user", "ix_bank_accounts_user_id"),
    "bank_connections": ("idx_bank_connections_user", "ix_bank_connections_user_id"),
}


def upgrade() -> None:
    op.add_column(
        "bank_accounts",
        sa.Column("history_synced_at", sa.DateTime(timezone=True), nullable=True),
    )
    for table, (duplicate, kept) in DUPLICATES.items():
        # Never leave the column without an index, whatever this database has.
        op.create_index(kept, table, ["user_id"], if_not_exists=True)
        op.drop_index(duplicate, table_name=table, if_exists=True)
    op.create_index(
        "idx_transactions_user_date",
        "transactions",
        ["user_id", "date"],
        if_not_exists=True,
    )
    op.drop_index("ix_transactions_user_id", table_name="transactions", if_exists=True)


def downgrade() -> None:
    op.create_index(
        "ix_transactions_user_id", "transactions", ["user_id"], if_not_exists=True
    )
    for table, (duplicate, _) in DUPLICATES.items():
        op.create_index(duplicate, table, ["user_id"], if_not_exists=True)
    op.drop_column("bank_accounts", "history_synced_at")
