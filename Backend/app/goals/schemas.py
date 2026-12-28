# Backend/app/goals/schemas.py
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator

from app.core.validation import STORABLE, Money, PositiveMoney, reject_null

_Name = Annotated[str, Field(max_length=100), STORABLE]
_Icon = Annotated[str, Field(max_length=50), STORABLE]
_Color = Annotated[str, Field(max_length=7), STORABLE]
_Note = Annotated[str, Field(max_length=200), STORABLE]


def _clean_name(value: str | None) -> str | None:
    if value is None:
        return None
    if not value.strip():
        raise ValueError("El nombre no puede estar vacío.")
    return value.strip()


class GoalCreate(BaseModel):
    name: _Name
    target_amount: PositiveMoney
    icon: _Icon = "piggy-bank"
    color: _Color = "#3B82F6"
    monthly_contribution: PositiveMoney | None = None
    deadline: date | None = None
    priority: int = Field(default=0, ge=0, le=1000)

    _name = field_validator("name")(_clean_name)


class GoalUpdate(BaseModel):
    name: _Name | None = None
    target_amount: PositiveMoney | None = None
    icon: _Icon | None = None
    color: _Color | None = None
    # These two can be removed from a goal by sending null.
    monthly_contribution: PositiveMoney | None = None
    deadline: date | None = None
    priority: int | None = Field(default=None, ge=0, le=1000)
    status: Literal["active", "completed", "cancelled"] | None = None

    _name = field_validator("name")(_clean_name)
    _no_null = field_validator(
        "name", "target_amount", "icon", "color", "priority", "status"
    )(reject_null)


class ContributionCreate(BaseModel):
    amount: Money
    note: _Note | None = None


class ContributionResponse(BaseModel):
    id: uuid.UUID
    goal_id: uuid.UUID
    amount: Decimal
    note: str | None
    created_at: datetime

    model_config = {"from_attributes": True}


class GoalResponse(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    name: str
    icon: str
    color: str
    target_amount: Decimal
    current_amount: Decimal
    monthly_contribution: Decimal | None
    deadline: date | None
    priority: int
    status: str
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    # Computed fields
    percentage: float
    days_remaining: int | None
    estimated_completion_date: date | None
    pace_status: str | None
    motivational_message: str
    recent_contributions: list[ContributionResponse]

    model_config = {"from_attributes": False}


class GoalSummaryResponse(BaseModel):
    goals: list[GoalResponse]
    total_saved: Decimal
    total_target: Decimal
    total_balance: Decimal
    reserved_for_goals: Decimal
    available_to_reserve: Decimal
    active_count: int
    completed_count: int
