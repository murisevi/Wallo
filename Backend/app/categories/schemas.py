"""Pydantic schemas for categories and categorisation."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field

# ── Category ──────────────────────────────────────────────────────────────


class CategoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    icon: str
    color: str
    type: str  # "expense" | "income"
    is_custom: bool


class CategoryCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    icon: str = Field(default="tag", max_length=50)
    color: str = Field(default="#6B7280", pattern=r"^#[0-9A-Fa-f]{6}$")
    type: str = Field(..., pattern=r"^(expense|income)$")


# ── Category Correction ───────────────────────────────────────────────────


class CategoryCorrectionRequest(BaseModel):
    category_id: uuid.UUID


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

    # One of its movements. Correcting it settles all of them.
    transaction_id: uuid.UUID
    name: str
    movements: int
    suggested_category: CategoryResponse | None


class SeenSuggestion(BaseModel):
    """What the user saw next to the button that confirms it."""

    transaction_id: uuid.UUID
    category_id: uuid.UUID


class AcceptSuggestionsRequest(BaseModel):
    suggestions: list[SeenSuggestion] = Field(..., min_length=1, max_length=100)


class AcceptSuggestionsResponse(BaseModel):
    accepted: int
    # Decided meanwhile, or with another suggestion now.
    skipped: int
    also_updated: int
