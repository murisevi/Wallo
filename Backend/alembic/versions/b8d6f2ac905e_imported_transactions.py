"""Remember where imported movements came from so the import can be undone."""

import sqlalchemy as sa
from alembic import op

revision = "b8d6f2ac905e"
down_revision = "a7c4e1b9d2f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "transactions",
        sa.Column("original_account_id", sa.Uuid(), sa.ForeignKey("bank_accounts.id")),
    )
    op.add_column("transactions", sa.Column("original_status", sa.String(10)))
    op.create_check_constraint(
        "original_status_has_account",
        "transactions",
        "original_status IS NULL OR original_account_id IS NOT NULL",
    )


def downgrade() -> None:
    # Keep visibility stable from the check until the columns are gone. Undo leaves
    # newly created rows on a disconnected account, with their origin still set.
    op.execute("LOCK TABLE bank_connections, bank_accounts IN SHARE MODE")
    op.execute("LOCK TABLE transactions IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM transactions t
                JOIN bank_accounts a ON a.id = t.account_id
                JOIN bank_connections c ON c.id = a.connection_id
                WHERE t.original_account_id IS NOT NULL AND c.status <> 'disconnected'
            ) THEN
                RAISE EXCEPTION 'Undo visible imports before downgrading transactions';
            END IF;
        END $$;
    """)
    op.drop_constraint(
        op.f("ck_transactions_original_status_has_account"),
        "transactions",
        type_="check",
    )
    op.drop_column("transactions", "original_status")
    op.drop_column("transactions", "original_account_id")
