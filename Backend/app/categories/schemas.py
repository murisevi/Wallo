"""Pydantic schemas for categories and categorisation."""

from __future__ import annotations

import uuid
from datetime import date as date_type
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# What a correction does with the other movements of the same merchant.
# "single_only": nothing, and it cannot. "single_default": nothing, unless the user asks
# for it. "merchant_default": they follow, unless the user says no.
CorrectionScope = Literal["single_only", "single_default", "merchant_default"]

# ── Category ──────────────────────────────────────────────────────────────


class CategoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    # The internal one. What the user reads is ``display_name``.
    name: str
    icon: str
    color: str
    type: str  # "expense" | "income"
    is_custom: bool
    display_name: str
    description: str
    aliases: list[str]
    # Its place among the usual ones. None if it goes with the rest.
    quick_order: int | None
    # Whether it can be chosen now. Old movements can still have it if not.
    selectable: bool
    budgetable: bool
    # It is the reason of one purchase: the shop does not tell it.
    is_one_off: bool


class CategoryCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    icon: str = Field(default="tag", max_length=50)
    color: str = Field(default="#6B7280", pattern=r"^#[0-9A-Fa-f]{6}$")
    type: str = Field(..., pattern=r"^(expense|income)$")


# ── Category Correction ───────────────────────────────────────────────────


class CategoryCorrectionRequest(BaseModel):
    category_id: uuid.UUID
    # Whether the others of the same merchant follow. Without it, only those of a shop
    # that always sells the same: see ``correction_scope`` in the movements.
    apply_to_similar: bool | None = None


class CategoryCorrectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    transaction_id: uuid.UUID
    old_category_id: uuid.UUID | None
    new_category_id: uuid.UUID
    confidence_score: float
    # Other transactions with the same merchant updated in the same call.
    also_updated: int


class UnconfirmedMerchant(BaseModel):
    """A shop without a category."""

    # The last of its movements without one. Correcting it settles the others, unless
    # the scope says that each one is different.
    transaction_id: uuid.UUID
    # When and how much it was, to tell it apart from the others.
    date: date_type
    amount: Decimal
    currency: str
    name: str
    # Those without a category. A correction can also reach some that have one.
    movements: int
    correction_scope: CorrectionScope
    suggested_category: CategoryResponse | None


class SeenSuggestion(BaseModel):
    """What the user saw next to the button that confirms it."""

    transaction_id: uuid.UUID
    category_id: uuid.UUID


class AcceptSuggestionsRequest(BaseModel):
    suggestions: list[SeenSuggestion] = Field(..., min_length=1, max_length=100)


class AcceptSuggestionsResponse(BaseModel):
    accepted: int
    # Decided meanwhile, with another suggestion now, or part of a transfer.
    skipped: int
    also_updated: int
