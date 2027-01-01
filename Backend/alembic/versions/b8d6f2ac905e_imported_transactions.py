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
    # Undo leaves recovered rows without an origin, and newly created ones on theirs,
    # which is disconnected. Anything else is still applied, even if the user has
    # disconnected the bank since then: without the columns it could not be undone.
    # Lock so that nothing changes from the check until the columns are gone.
    op.execute("LOCK TABLE bank_connections, bank_accounts IN SHARE MODE")
    op.execute("LOCK TABLE transactions IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM transactions t
                JOIN bank_accounts a ON a.id = t.account_id
                JOIN bank_connections c ON c.id = a.connection_id
                WHERE t.account_id <> t.original_account_id
                OR (t.original_account_id IS NOT NULL AND c.status <> 'disconnected')
            ) THEN
                RAISE EXCEPTION 'Undo the imports before downgrading transactions';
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
