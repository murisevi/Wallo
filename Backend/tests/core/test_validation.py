"""T3.9 — The API rejects what the database would reject, or round in silence."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from pydantic import BaseModel, ValidationError
from sqlalchemy import Column

from app.auth.models import User
from app.auth.schemas import UserCreate, UserProfileUpdate
from app.auth.service import create_user_session
from app.budgets.schemas import BudgetCreate, BudgetUpdate
from app.core.validation import MAX_MONEY
from app.goals.models import GoalContribution, SavingsGoal
from app.goals.schemas import ContributionCreate, GoalCreate, GoalUpdate
from tests.conftest import TestSessionLocal

USERS = User.__table__.c
GOALS = SavingsGoal.__table__.c
CONTRIBUTIONS = GoalContribution.__table__.c

VALID: dict[type[BaseModel], dict[str, Any]] = {
    UserCreate: {"email": "a@example.com", "name": "Ana", "password": "x"},
    UserProfileUpdate: {},
    GoalCreate: {"name": "Viaje", "target_amount": "100"},
    GoalUpdate: {},
    ContributionCreate: {"amount": "10"},
    BudgetCreate: {
        "category_id": uuid.uuid4(),
        "amount_limit": "100",
        "month": 1,
        "year": 2026,
    },
    BudgetUpdate: {"amount_limit": "100"},
}


@pytest.fixture
async def user_id() -> uuid.UUID:
    async with TestSessionLocal() as db:
        user = User(
            email="validation@example.com",
            name="Validation",
            hashed_password="unused",  # noqa: S106 - nobody logs in
        )
        db.add(user)
        await db.commit()
    return user.id


@pytest.fixture
async def api(client: AsyncClient, user_id: uuid.UUID) -> AsyncClient:
    async with TestSessionLocal() as db:
        token, _ = await create_user_session(db, user_id)
        await db.commit()
    client.headers["Authorization"] = f"Bearer {token}"
    return client


def _errors(model: type[BaseModel], field: str, value: Any) -> list[str]:
    """Types of the errors of that field, with the rest of the model valid."""
    try:
        model.model_validate({**VALID[model], field: value})
    except ValidationError as error:
        assert {e["loc"] for e in error.errors()} == {(field,)}
        return [e["type"] for e in error.errors()]
    return []


@pytest.mark.parametrize(
    ("model", "field", "column"),
    [
        (UserCreate, "name", USERS.name),
        (UserProfileUpdate, "full_name", USERS.name),
        (GoalCreate, "name", GOALS.name),
        (GoalCreate, "icon", GOALS.icon),
        (GoalCreate, "color", GOALS.color),
        (GoalUpdate, "name", GOALS.name),
        (GoalUpdate, "icon", GOALS.icon),
        (GoalUpdate, "color", GOALS.color),
        (ContributionCreate, "note", CONTRIBUTIONS.note),
    ],
)
def test_texts_fit_in_their_column(
    model: type[BaseModel], field: str, column: Column[str]
) -> None:
    length = column.type.length  # type: ignore[attr-defined]
    assert _errors(model, field, "ñ" * length) == []
    assert _errors(model, field, "ñ" * (length + 1)) == ["string_too_long"]
    # PostgreSQL cannot store it.
    assert _errors(model, field, "a\x00b") == ["value_error"]


@pytest.mark.parametrize(
    ("model", "field"),
    [
        (GoalCreate, "target_amount"),
        (GoalCreate, "monthly_contribution"),
        (GoalUpdate, "target_amount"),
        (GoalUpdate, "monthly_contribution"),
        (BudgetCreate, "amount_limit"),
        (BudgetUpdate, "amount_limit"),
    ],
)
def test_amounts_are_stored_as_they_were_sent(
    model: type[BaseModel], field: str
) -> None:
    for valid in ("0.01", "19.90", "19.900", 20, MAX_MONEY):
        assert _errors(model, field, valid) == [], valid
    # 0.001 used to be stored as zero, and 10.005 as another amount.
    for invalid in ("0.001", "10.005", MAX_MONEY + 1, 0, "-5"):
        assert _errors(model, field, invalid) == ["value_error"], invalid
    for not_a_number in ("NaN", "Infinity", "-Infinity"):
        assert len(_errors(model, field, not_a_number)) == 1, not_a_number


def test_contributions_can_be_withdrawals() -> None:
    assert _errors(ContributionCreate, "amount", "-10.50") == []
    assert _errors(ContributionCreate, "amount", "-10.505") == ["value_error"]


async def test_patch_of_a_goal_cannot_empty_what_is_required(api: AsyncClient) -> None:
    created = await api.post(
        "/api/v1/goals/",
        json={
            "name": "Viaje",
            "target_amount": "100",
            "monthly_contribution": "10",
            "deadline": "2099-01-01",
        },
    )
    assert created.status_code == 201
    url = f"/api/v1/goals/{created.json()['id']}"
    before = (await api.get(url)).json()

    for field in ("name", "target_amount", "icon", "color", "priority", "status"):
        response = await api.patch(url, json={field: None})
        assert response.status_code == 422, field
        assert response.json()["detail"][0]["loc"] == ["body", field]
    assert (await api.get(url)).json() == before

    # These two are optional, and null is the way to remove them.
    response = await api.patch(
        url, json={"monthly_contribution": None, "deadline": None}
    )
    assert response.status_code == 200
    assert response.json()["monthly_contribution"] is None
    assert response.json()["deadline"] is None
    assert response.json()["name"] == "Viaje"


async def test_patch_of_the_profile_cannot_empty_it(api: AsyncClient) -> None:
    for field in ("full_name", "email", "currency"):
        response = await api.patch("/api/v1/auth/profile", json={field: None})
        assert response.status_code == 422, field

    response = await api.patch("/api/v1/auth/profile", json={"full_name": "Otra Ana"})
    assert response.status_code == 200
    assert response.json()["full_name"] == "Otra Ana"
    assert response.json()["currency"] == "EUR"


async def test_goal_that_would_take_millions_of_years(api: AsyncClient) -> None:
    """It used to break the whole list, not only this goal."""
    created = await api.post(
        "/api/v1/goals/",
        json={
            "name": "Infinito",
            "target_amount": str(MAX_MONEY),
            "monthly_contribution": "0.01",
        },
    )
    assert created.status_code == 201
    assert created.json()["estimated_completion_date"] is None

    listed = await api.get("/api/v1/goals/")
    assert listed.status_code == 200
    assert [goal["id"] for goal in listed.json()["goals"]] == [created.json()["id"]]


async def test_contributions_cannot_exceed_the_column(
    api: AsyncClient, user_id: uuid.UUID
) -> None:
    async with TestSessionLocal() as db:
        goal = SavingsGoal(
            user_id=user_id,
            name="Lleno",
            target_amount=MAX_MONEY,
            current_amount=MAX_MONEY,
        )
        db.add(goal)
        await db.commit()

    response = await api.post(
        f"/api/v1/goals/{goal.id}/contributions", json={"amount": "0.01"}
    )

    assert response.status_code == 400
    assert "máximo" in response.json()["detail"]
    async with TestSessionLocal() as db:
        stored = await db.get_one(SavingsGoal, goal.id)
        assert Decimal(str(stored.current_amount)) == MAX_MONEY


async def test_search_rejects_what_postgres_cannot_compare(api: AsyncClient) -> None:
    response = await api.post(
        "/api/v1/transactions/search", json={"search": "caf\x00e"}
    )
    assert response.status_code == 422
