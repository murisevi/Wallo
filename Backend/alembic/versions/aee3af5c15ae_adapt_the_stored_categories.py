"""Adapt what is stored to the new way of giving categories.

- The suggestions of the trained model go away: Wallo no longer has it. The categories
  that it assigned stay, because they may be right and the reports use them.
- A category that the user chose is marked as decided by them. The version before last
  did not mark some of them.
- There are two new system categories, and the own ones with the same name join them.

What changes in the rows of a user is written down first, to give it back.
"""

from collections import defaultdict
from decimal import Decimal

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "aee3af5c15ae"
down_revision = "d4e5f6a7b8c9"
branch_labels = None
depends_on = None

NEW_CATEGORIES = (
    ("Viajes", "plane", "#0284C7"),
    ("Pagos a personas", "users", "#0891B2"),
)
# Everything with a category, except the budgets: a month has one for each category.
REFERENCES = (
    ("transactions", "category_id"),
    ("transactions", "suggested_category_id"),
    ("category_corrections", "predicted_category_id"),
    ("category_corrections", "corrected_category_id"),
    ("merchant_mappings", "category_id"),
    # It only exists if the new recurring charges were installed before.
    ("recurring_charges", "category_id"),
)


def upgrade() -> None:
    op.create_table(
        "category_backups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("table_name", sa.String(63), nullable=False),
        sa.Column("row_id", sa.Uuid(), nullable=False),
        sa.Column("previous", postgresql.JSONB(), nullable=False),
    )
    op.create_index(
        op.f("ix_category_backups_user_id"), "category_backups", ["user_id"]
    )
    _forget_the_trained_model()
    _mark_what_the_user_chose()
    connection = op.get_bind()
    for name, icon, color in NEW_CATEGORIES:
        connection.execute(
            sa.text(
                """
                INSERT INTO categories (id, name, icon, color, type, is_custom)
                SELECT gen_random_uuid(), CAST(:name AS varchar), :icon, :color,
                       'expense', false
                WHERE NOT EXISTS (
                    SELECT 1 FROM categories
                    WHERE user_id IS NULL AND name = CAST(:name AS varchar)
                )
                """
            ),
            {"name": name, "icon": icon, "color": color},
        )
        _join_the_own_ones(connection, name)


def downgrade() -> None:
    connection = op.get_bind()
    for name, _, _ in NEW_CATEGORIES:
        _give_the_own_ones_back(connection, name)
    # Unless the user has decided it again.
    op.execute(
        """
        UPDATE transactions AS movement
        SET is_manually_corrected = false
        FROM category_backups AS backup
        WHERE backup.table_name = 'transactions' AND backup.row_id = movement.id
          AND backup.previous ? 'is_manually_corrected'
          AND movement.categorization_method = 'manual'
          AND movement.category_id IS NOT DISTINCT FROM
              CAST(backup.previous ->> 'category_id' AS uuid)
        """
    )
    # Unless something else decided it.
    op.execute(
        """
        UPDATE transactions AS movement
        SET suggested_category_id = suggested.id,
            suggested_confidence_score =
                CAST(backup.previous ->> 'suggested_confidence_score' AS float),
            suggested_categorization_method = 'ml_suggested'
        FROM category_backups AS backup
        JOIN categories AS suggested
          ON suggested.id = CAST(backup.previous ->> 'suggested_category_id' AS uuid)
        WHERE backup.table_name = 'transactions' AND backup.row_id = movement.id
          AND backup.previous ? 'suggested_confidence_score'
          AND movement.category_id IS NULL AND movement.suggested_category_id IS NULL
          AND NOT movement.is_manually_corrected
        """
    )
    op.drop_table("category_backups")


def _forget_the_trained_model() -> None:
    op.execute(
        """
        INSERT INTO category_backups (user_id, table_name, row_id, previous)
        SELECT user_id, 'transactions', id, jsonb_build_object(
            'suggested_category_id', suggested_category_id,
            'suggested_confidence_score', suggested_confidence_score
        )
        FROM transactions WHERE suggested_categorization_method = 'ml_suggested'
        """
    )
    op.execute(
        """
        UPDATE transactions
        SET suggested_category_id = NULL,
            suggested_confidence_score = NULL,
            suggested_categorization_method = NULL
        WHERE suggested_categorization_method = 'ml_suggested'
        """
    )


def _mark_what_the_user_chose() -> None:
    """If they chose no category, nothing tells it from a movement without one."""
    op.execute(
        """
        INSERT INTO category_backups (user_id, table_name, row_id, previous)
        SELECT user_id, 'transactions', id, jsonb_build_object(
            'is_manually_corrected', false, 'category_id', category_id
        )
        FROM transactions
        WHERE categorization_method = 'manual' AND NOT is_manually_corrected
        """
    )
    op.execute(
        "UPDATE transactions SET is_manually_corrected = true "
        "WHERE categorization_method = 'manual' AND NOT is_manually_corrected"
    )


# ── The own categories with the name of a system one ─────────────────────────


def _references(connection: sa.Connection) -> list[tuple[str, str]]:
    inspector = sa.inspect(connection)
    return [
        (table, column)
        for table, column in REFERENCES
        if column in {each["name"] for each in inspector.get_columns(table)}
    ]


def _join_the_own_ones(connection: sa.Connection, name: str) -> None:
    pairs = connection.execute(
        sa.text(
            """
            SELECT own.id AS own, own.user_id AS user_id, system.id AS system
            FROM categories AS own
            JOIN categories AS system
              ON system.user_id IS NULL AND system.name = CAST(:name AS varchar)
            WHERE own.user_id IS NOT NULL
              AND own.type = 'expense'
              AND lower(btrim(own.name)) = lower(system.name)
            ORDER BY own.created_at, own.id
            """
        ),
        {"name": name},
    )
    all_pairs = [dict(pair) for pair in pairs.mappings()]
    # Before joining any: two own ones can have a budget in the same month.
    for pair in all_pairs:
        connection.execute(
            sa.text(
                """
                INSERT INTO category_backups (user_id, table_name, row_id, previous)
                SELECT user_id, 'categories', id, to_jsonb(categories)
                FROM categories WHERE id = :own
                UNION ALL
                SELECT user_id, 'budgets', id, to_jsonb(budgets)
                FROM budgets WHERE category_id = :own
                """
            ),
            pair,
        )
    for user_id, system in {(pair["user_id"], pair["system"]) for pair in all_pairs}:
        connection.execute(
            sa.text(
                """
                INSERT INTO category_backups (user_id, table_name, row_id, previous)
                SELECT user_id, 'budgets', id, to_jsonb(budgets)
                FROM budgets WHERE category_id = :system AND user_id = :user_id
                """
            ),
            {"system": system, "user_id": user_id},
        )
    for pair in all_pairs:
        _join(connection, pair)


def _join(connection: sa.Connection, pair: dict) -> None:
    for table, column in _references(connection):
        connection.execute(
            sa.text(
                f"""
                INSERT INTO category_backups (user_id, table_name, row_id, previous)
                SELECT user_id, '{table}', id, jsonb_build_object('{column}', {column})
                FROM {table} WHERE {column} = :own
                """  # noqa: S608
            ),
            pair,
        )
        connection.execute(
            sa.text(
                f"UPDATE {table} SET {column} = :system "  # noqa: S608
                f"WHERE {column} = :own"
            ),
            pair,
        )
    # A month has one budget per category: if both had one, they are added up.
    same_month = """
        kept.category_id = :system AND extra.category_id = :own
        AND kept.user_id = extra.user_id
        AND (kept.year, kept.month) = (extra.year, extra.month)
    """
    for statement in (
        "UPDATE budgets AS kept SET amount_limit = kept.amount_limit"  # noqa: S608
        f" + extra.amount_limit FROM budgets AS extra WHERE {same_month}",
        f"DELETE FROM budgets AS extra USING budgets AS kept WHERE {same_month}",  # noqa: S608
        "UPDATE budgets SET category_id = :system WHERE category_id = :own",
        "DELETE FROM categories WHERE id = :own",
    ):
        connection.execute(sa.text(statement), pair)


def _give_the_own_ones_back(connection: sa.Connection, name: str) -> None:
    """Each one with what it had. What came later stays in the system one."""
    system = connection.scalar(
        sa.text("SELECT id FROM categories WHERE user_id IS NULL AND name = :name"),
        {"name": name},
    )
    params = {"system": system, "name": name}
    own = """
        SELECT row_id FROM category_backups
        WHERE table_name = 'categories'
          AND lower(btrim(previous ->> 'name')) = lower(:name)
    """
    connection.execute(
        sa.text(
            f"""
            INSERT INTO categories
            SELECT (jsonb_populate_record(NULL::categories, previous)).*
            FROM category_backups
            WHERE table_name = 'categories' AND row_id IN ({own})
            """  # noqa: S608
        ),
        params,
    )
    for table, column in _references(connection):
        connection.execute(
            sa.text(
                f"""
                UPDATE {table} AS changed
                SET {column} = CAST(backup.previous ->> '{column}' AS uuid)
                FROM category_backups AS backup
                WHERE backup.table_name = '{table}' AND backup.row_id = changed.id
                  AND NOT backup.previous ? 'is_manually_corrected'
                  AND CAST(backup.previous ->> '{column}' AS uuid) IN ({own})
                  AND changed.{column} = :system
                """  # noqa: S608
            ),
            params,
        )
    _give_the_budgets_back(connection, params, own)
    # The version before does not know it, so it only stays if something has it.
    used = " UNION ALL ".join(
        f"SELECT {column} FROM {table}"  # noqa: S608
        for table, column in (*_references(connection), ("budgets", "category_id"))
    )
    connection.execute(
        sa.text(
            "DELETE FROM categories WHERE id = :system "  # noqa: S608
            f"AND id NOT IN (SELECT * FROM ({used}) AS used(id) WHERE id IS NOT NULL)"
        ),
        params,
    )


def _give_the_budgets_back(connection: sa.Connection, params: dict, own: str) -> None:
    """If the user changed the limit since then, each one gets its part of it."""
    before = connection.execute(
        sa.text(
            f"""
            SELECT previous, user_id, CAST(previous ->> 'year' AS int) AS year,
                   CAST(previous ->> 'month' AS int) AS month,
                   CAST(previous ->> 'amount_limit' AS numeric) AS amount
            FROM category_backups
            WHERE table_name = 'budgets' AND (
                CAST(previous ->> 'category_id' AS uuid) IN ({own})
                OR CAST(previous ->> 'category_id' AS uuid) = :system
            )
            ORDER BY id
            """  # noqa: S608
        ),
        params,
    )
    months = defaultdict(list)
    for row in before.mappings():
        months[row["user_id"], row["year"], row["month"]].append(row)
    for (user_id, year, month), rows in months.items():
        now = connection.scalar(
            sa.text(
                """
                DELETE FROM budgets
                WHERE category_id = :system AND user_id = :user_id
                  AND year = :year AND month = :month
                RETURNING amount_limit
                """
            ),
            {**params, "user_id": user_id, "year": year, "month": month},
        )
        if now is None:
            continue  # The user removed it
        total = sum(row["amount"] for row in rows)
        left = now
        for position, row in enumerate(rows, 1):
            part = (row["amount"] * now / total).quantize(Decimal("0.01"))
            amount = left if position == len(rows) else part
            left -= amount
            connection.execute(
                sa.text(
                    """
                    INSERT INTO budgets SELECT (jsonb_populate_record(
                        NULL::budgets,
                        previous || jsonb_build_object(
                            'amount_limit', CAST(:amount AS numeric)
                        )
                    )).*
                    FROM category_backups
                    WHERE table_name = 'budgets' AND row_id = :id
                    """
                ),
                {"amount": amount, "id": row["previous"]["id"]},
            )
