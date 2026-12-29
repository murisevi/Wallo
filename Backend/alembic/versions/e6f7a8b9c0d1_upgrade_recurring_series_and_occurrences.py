"""Upgrade recurring_charges schema and add recurring_occurrences table.

Revision ID: e6f7a8b9c0d1
Revises: d4e5f6a7b8c9
Create Date: 2026-12-29 10:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "e6f7a8b9c0d1"
down_revision: str | None = "d4e5f6a7b8c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON_TYPE = sa.JSON().with_variant(JSONB, "postgresql")
_ACTIVE_SERIES_KEY = sa.text("series_key IS NOT NULL AND status <> 'rejected'")
_IGNORED_HINT = sa.text("charge_id IS NULL")


def upgrade() -> None:
    dialect = op.get_bind().dialect.name

    with op.batch_alter_table("recurring_charges") as batch_op:
        batch_op.drop_constraint("uq_recurring_charges_user_merchant", type_="unique")
        batch_op.alter_column(
            "merchant_key",
            existing_type=sa.String(length=100),
            type_=sa.String(length=120),
            existing_nullable=False,
        )
        batch_op.alter_column(
            "periodicity",
            existing_type=sa.String(length=10),
            type_=sa.String(length=16),
            existing_nullable=False,
        )
        batch_op.alter_column(
            "status",
            existing_type=sa.String(length=20),
            server_default="suggested",
            existing_nullable=False,
        )
        batch_op.add_column(
            sa.Column("series_key", sa.String(length=160), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "direction",
                sa.String(length=4),
                nullable=False,
                server_default="DBIT",
            )
        )
        batch_op.add_column(
            sa.Column(
                "source",
                sa.String(length=10),
                nullable=False,
                server_default="auto",
            )
        )
        batch_op.add_column(sa.Column("category_id", sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column("account_id", sa.Uuid(), nullable=True))
        batch_op.add_column(
            sa.Column("amount_min", sa.Numeric(precision=12, scale=2), nullable=True)
        )
        batch_op.add_column(
            sa.Column("amount_max", sa.Numeric(precision=12, scale=2), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "amount_type",
                sa.String(length=15),
                nullable=False,
                server_default="fixed",
            )
        )
        batch_op.add_column(
            sa.Column(
                "previous_amount", sa.Numeric(precision=12, scale=2), nullable=True
            )
        )
        batch_op.add_column(sa.Column("price_changed_at", sa.Date(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "anchor_type",
                sa.String(length=20),
                nullable=False,
                server_default="FIXED_DOM",
            )
        )
        batch_op.add_column(
            sa.Column(
                "anchor_value",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "weekend_mode",
                sa.String(length=10),
                nullable=False,
                server_default="none",
            )
        )
        batch_op.add_column(sa.Column("first_seen_date", sa.Date(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "confidence",
                sa.Float(),
                nullable=False,
                server_default=sa.text("0.5"),
            )
        )
        batch_op.add_column(
            sa.Column("end_reason", sa.String(length=30), nullable=True)
        )
        batch_op.add_column(sa.Column("paused_at", sa.Date(), nullable=True))
        batch_op.add_column(sa.Column("ended_at", sa.Date(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "is_user_modified",
                sa.Boolean(),
                nullable=False,
                server_default="false",
            )
        )
        batch_op.add_column(sa.Column("edited_fields", _JSON_TYPE, nullable=True))
        batch_op.add_column(sa.Column("resumed_at", sa.Date(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "needs_review",
                sa.Boolean(),
                nullable=False,
                server_default="false",
            )
        )
        batch_op.add_column(sa.Column("merged_into_id", sa.Uuid(), nullable=True))
        batch_op.add_column(
            sa.Column("match_merchant_pattern", sa.String(length=160), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "match_amount_min", sa.Numeric(precision=12, scale=2), nullable=True
            )
        )
        batch_op.add_column(
            sa.Column(
                "match_amount_max", sa.Numeric(precision=12, scale=2), nullable=True
            )
        )
        batch_op.add_column(
            sa.Column("installment_start_date", sa.Date(), nullable=True)
        )
        batch_op.add_column(sa.Column("contract_end_date", sa.Date(), nullable=True))
        batch_op.add_column(sa.Column("notes", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("signals", _JSON_TYPE, nullable=True))
        batch_op.create_foreign_key(
            op.f("fk_recurring_charges_category_id_categories"),
            "categories",
            ["category_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            op.f("fk_recurring_charges_account_id_bank_accounts"),
            "bank_accounts",
            ["account_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            op.f("fk_recurring_charges_merged_into_id_recurring_charges"),
            "recurring_charges",
            ["merged_into_id"],
            ["id"],
            ondelete="CASCADE",
        )

    # Lossless data migration for existing recurring_charges rows
    if dialect == "sqlite":
        op.execute(
            """
            UPDATE recurring_charges
            SET
                status = CASE status
                    WHEN 'possible' THEN 'suggested'
                    WHEN 'confirmed' THEN CASE
                        WHEN user_confirmed OR occurrence_count >= 3 THEN 'active'
                        ELSE 'suggested'
                    END
                    WHEN 'dismissed' THEN 'rejected'
                    ELSE status
                END,
                first_seen_date = COALESCE(first_seen_date, last_seen_date),
                amount_min = COALESCE(amount_min, amount),
                amount_max = COALESCE(amount_max, amount),
                anchor_value = COALESCE(
                    CAST(strftime('%d', last_seen_date) AS INTEGER), 1
                ),
                series_key = COALESCE(
                    series_key,
                    'DBIT|' || merchant_key || '|' || periodicity || '|legacy'
                )
            """
        )
    else:
        op.execute(
            """
            UPDATE recurring_charges
            SET
                status = CASE status
                    WHEN 'possible' THEN 'suggested'
                    WHEN 'confirmed' THEN CASE
                        WHEN user_confirmed OR occurrence_count >= 3 THEN 'active'
                        ELSE 'suggested'
                    END
                    WHEN 'dismissed' THEN 'rejected'
                    ELSE status
                END,
                first_seen_date = COALESCE(first_seen_date, last_seen_date),
                amount_min = COALESCE(amount_min, amount),
                amount_max = COALESCE(amount_max, amount),
                anchor_value = COALESCE(
                    EXTRACT(DAY FROM last_seen_date)::integer, 1
                ),
                series_key = COALESCE(
                    series_key,
                    'DBIT|' || merchant_key || '|' || periodicity || '|legacy'
                )
            """
        )

    with op.batch_alter_table("recurring_charges") as batch_op:
        batch_op.create_check_constraint(
            op.f("ck_recurring_charges_direction"),
            "direction IN ('DBIT', 'CRDT')",
        )
        batch_op.create_check_constraint(
            op.f("ck_recurring_charges_source"),
            "source IN ('auto', 'manual')",
        )
        batch_op.create_check_constraint(
            op.f("ck_recurring_charges_status"),
            "status IN ('suggested', 'active', 'overdue', 'paused', "
            "'ended', 'rejected', 'suspended')",
        )

    op.create_index(
        "uq_recurring_charges_user_series_key",
        "recurring_charges",
        ["user_id", "series_key"],
        unique=True,
        postgresql_where=_ACTIVE_SERIES_KEY,
        sqlite_where=_ACTIVE_SERIES_KEY,
    )
    op.create_index(
        "ix_recurring_charges_user_status_next",
        "recurring_charges",
        ["user_id", "status", "next_predicted_date"],
        unique=False,
    )

    op.create_table(
        "recurring_occurrences",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("charge_id", sa.Uuid(), nullable=False),
        sa.Column("transaction_id", sa.Uuid(), nullable=False),
        sa.Column(
            "match_method",
            sa.String(length=15),
            server_default="auto",
            nullable=False,
        ),
        sa.Column("expected_date", sa.Date(), nullable=True),
        sa.Column("expected_amount", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "match_method IN ('auto', 'manual')",
            name=op.f("ck_recurring_occurrences_match_method"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_recurring_occurrences_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["charge_id"],
            ["recurring_charges.id"],
            name=op.f("fk_recurring_occurrences_charge_id_recurring_charges"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id"],
            ["transactions.id"],
            name=op.f("fk_recurring_occurrences_transaction_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recurring_occurrences")),
        sa.UniqueConstraint(
            "transaction_id",
            name="uq_recurring_occurrences_transaction",
        ),
    )
    op.create_index(
        op.f("ix_recurring_occurrences_user_id"),
        "recurring_occurrences",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_recurring_occurrences_charge_id"),
        "recurring_occurrences",
        ["charge_id"],
        unique=False,
    )
    op.create_index(
        "ix_recurring_occurrences_charge_transaction",
        "recurring_occurrences",
        ["charge_id", "transaction_id"],
        unique=False,
    )

    op.create_table(
        "recurring_exclusions",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("charge_id", sa.Uuid(), nullable=True),
        sa.Column("transaction_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_recurring_exclusions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["charge_id"],
            ["recurring_charges.id"],
            name=op.f("fk_recurring_exclusions_charge_id_recurring_charges"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id"],
            ["transactions.id"],
            name=op.f("fk_recurring_exclusions_transaction_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recurring_exclusions")),
        sa.UniqueConstraint(
            "charge_id",
            "transaction_id",
            name="uq_recurring_exclusions_charge_transaction",
        ),
    )
    op.create_index(
        op.f("ix_recurring_exclusions_user_id"),
        "recurring_exclusions",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_recurring_exclusions_transaction_id"),
        "recurring_exclusions",
        ["transaction_id"],
        unique=False,
    )
    op.create_index(
        "uq_recurring_exclusions_hint",
        "recurring_exclusions",
        ["transaction_id"],
        unique=True,
        postgresql_where=_IGNORED_HINT,
        sqlite_where=_IGNORED_HINT,
    )


def downgrade() -> None:
    op.drop_index("uq_recurring_exclusions_hint", table_name="recurring_exclusions")
    op.drop_index(
        op.f("ix_recurring_exclusions_transaction_id"),
        table_name="recurring_exclusions",
    )
    op.drop_index(
        op.f("ix_recurring_exclusions_user_id"), table_name="recurring_exclusions"
    )
    op.drop_table("recurring_exclusions")
    op.drop_index(
        "ix_recurring_occurrences_charge_transaction",
        table_name="recurring_occurrences",
    )
    op.drop_index(
        op.f("ix_recurring_occurrences_charge_id"),
        table_name="recurring_occurrences",
    )
    op.drop_index(
        op.f("ix_recurring_occurrences_user_id"),
        table_name="recurring_occurrences",
    )
    op.drop_table("recurring_occurrences")

    op.drop_index(
        "ix_recurring_charges_user_status_next", table_name="recurring_charges"
    )
    op.drop_index(
        "uq_recurring_charges_user_series_key", table_name="recurring_charges"
    )

    with op.batch_alter_table("recurring_charges") as batch_op:
        batch_op.drop_constraint(op.f("ck_recurring_charges_status"), type_="check")
        batch_op.drop_constraint(op.f("ck_recurring_charges_source"), type_="check")
        batch_op.drop_constraint(op.f("ck_recurring_charges_direction"), type_="check")

    # The previous version only knows expenses: an income would be shown as one.
    op.execute("DELETE FROM recurring_charges WHERE direction = 'CRDT'")
    # And it allows one row per merchant. Keep the one that the user cares about most:
    # confirmed first, then the ones in use, then the most recent.
    op.execute(
        """
        DELETE FROM recurring_charges
        WHERE id IN (
            SELECT id FROM (
                SELECT
                    id,
                    ROW_NUMBER() OVER (
                        PARTITION BY user_id, SUBSTR(merchant_key, 1, 100)
                        ORDER BY
                            CASE
                                WHEN status IN ('rejected', 'ended') THEN 1
                                ELSE 0
                            END,
                            CASE WHEN user_confirmed THEN 0 ELSE 1 END,
                            CASE status
                                WHEN 'active' THEN 0
                                WHEN 'overdue' THEN 0
                                WHEN 'suspended' THEN 1
                                WHEN 'paused' THEN 2
                                WHEN 'suggested' THEN 3
                                WHEN 'rejected' THEN 4
                                ELSE 5
                            END,
                            last_seen_date DESC,
                            id
                    ) AS position
                FROM recurring_charges
            ) AS ranked
            WHERE position > 1
        )
        """
    )
    op.execute(
        """
        UPDATE recurring_charges
        SET
            status = CASE status
                WHEN 'suggested' THEN 'possible'
                WHEN 'active' THEN 'confirmed'
                WHEN 'overdue' THEN 'confirmed'
                WHEN 'rejected' THEN 'dismissed'
                WHEN 'ended' THEN 'dismissed'
                WHEN 'paused' THEN 'dismissed'
                ELSE status
            END,
            periodicity = CASE
                WHEN periodicity IN ('WEEKLY', 'MONTHLY', 'ANNUAL') THEN periodicity
                WHEN periodicity IN (
                    'BIWEEKLY', 'SEMI_MONTHLY', 'BIMONTHLY', 'QUARTERLY'
                ) THEN 'MONTHLY'
                ELSE 'ANNUAL'
            END,
            merchant_key = SUBSTR(merchant_key, 1, 100)
        """
    )

    with op.batch_alter_table("recurring_charges") as batch_op:
        batch_op.drop_constraint(
            op.f("fk_recurring_charges_merged_into_id_recurring_charges"),
            type_="foreignkey",
        )
        batch_op.drop_constraint(
            op.f("fk_recurring_charges_account_id_bank_accounts"), type_="foreignkey"
        )
        batch_op.drop_constraint(
            op.f("fk_recurring_charges_category_id_categories"), type_="foreignkey"
        )
        for col in (
            "signals",
            "notes",
            "contract_end_date",
            "installment_start_date",
            "match_amount_max",
            "match_amount_min",
            "match_merchant_pattern",
            "merged_into_id",
            "needs_review",
            "resumed_at",
            "edited_fields",
            "is_user_modified",
            "ended_at",
            "paused_at",
            "end_reason",
            "confidence",
            "first_seen_date",
            "weekend_mode",
            "anchor_value",
            "anchor_type",
            "price_changed_at",
            "previous_amount",
            "amount_type",
            "amount_max",
            "amount_min",
            "account_id",
            "category_id",
            "source",
            "direction",
            "series_key",
        ):
            batch_op.drop_column(col)

        batch_op.alter_column(
            "status",
            existing_type=sa.String(length=20),
            server_default="possible",
            existing_nullable=False,
        )
        batch_op.alter_column(
            "periodicity",
            existing_type=sa.String(length=16),
            type_=sa.String(length=10),
            existing_nullable=False,
        )
        batch_op.alter_column(
            "merchant_key",
            existing_type=sa.String(length=120),
            type_=sa.String(length=100),
            existing_nullable=False,
        )
        batch_op.create_unique_constraint(
            "uq_recurring_charges_user_merchant",
            ["user_id", "merchant_key"],
        )
