"""Create the system categories that are missing, every time that the server starts."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.categories.catalog import CATALOG, NON_SPENDING_CATEGORIES
from app.categories.models import Category

__all__ = ["DEFAULT_CATEGORIES", "NON_SPENDING_CATEGORIES", "seed_default_categories"]

logger = logging.getLogger(__name__)

DEFAULT_CATEGORIES: list[dict[str, str]] = [
    {"name": each.name, "icon": each.icon, "color": each.color, "type": each.type}
    for each in CATALOG
    if not each.is_former
]
_GENERIC_COLOR = "#6B7280"


async def seed_default_categories(db: AsyncSession) -> dict[str, uuid.UUID]:
    """Insert the system categories that do not exist yet. Commits.

    A category is the same one if its name and its type are: that is why the catalogue
    never changes them. Returns the id of each name.
    """
    if db.get_bind().dialect.name == "postgresql":
        # Two servers that start at once would both miss the same category.
        name = func.hashtextextended("seed categories", 0)
        await db.execute(select(func.pg_advisory_xact_lock(name)))
    existing: dict[tuple[str, str], Category] = {}
    for category in await db.scalars(
        select(Category)
        .where(Category.is_custom.is_(False), Category.user_id.is_(None))
        .order_by(Category.created_at, Category.id)
    ):
        first = existing.setdefault((category.name, category.type), category)
        if first is not category:
            # Both may have movements, rules and budgets: a person has to look at them.
            logger.warning(
                "category_duplicated kept=%s ignored=%s", first.id, category.id
            )

    changed = False
    for wanted in DEFAULT_CATEGORIES:
        identity = wanted["name"], wanted["type"]
        found = existing.get(identity)
        if found is None:
            existing[identity] = Category(**wanted, is_custom=False, user_id=None)
            db.add(existing[identity])
            changed = True
            continue
        # Some were created before there were colours.
        if found.color == _GENERIC_COLOR != wanted["color"]:
            found.color = wanted["color"]
            changed = True
        if found.icon != wanted["icon"]:
            found.icon = wanted["icon"]
            changed = True
    if changed:
        await db.flush()
    ids = {name: category.id for (name, _), category in existing.items()}
    # Also when nothing changes: it lets the next server in.
    await db.commit()
    return ids
