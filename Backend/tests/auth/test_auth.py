import asyncio
import threading
from collections.abc import Callable

import pytest
from httpx import AsyncClient

from app.auth import service


@pytest.mark.asyncio
async def test_register_and_login(client: AsyncClient) -> None:
    # Register
    resp = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "test@example.com",
            "name": "Test User",
            "password": "Secret123!",
        },
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["email"] == "test@example.com"
    assert data["name"] == "Test User"
    assert "id" in data
    assert "hashed_password" not in data

    # Login
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "test@example.com", "password": "Secret123!"},
    )
    assert resp.status_code == 200
    token_data = resp.json()
    assert "access_token" in token_data
    assert token_data["token_type"] == "bearer"  # noqa: S105

    # GET /me with token
    token = token_data["access_token"]
    resp = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    me_data = resp.json()
    assert me_data["email"] == "test@example.com"


@pytest.mark.asyncio
async def test_register_duplicate_email(client: AsyncClient) -> None:
    payload = {"email": "dup@example.com", "name": "Dup", "password": "Secret123!"}
    resp = await client.post("/api/v1/auth/register", json=payload)
    assert resp.status_code == 201

    resp = await client.post("/api/v1/auth/register", json=payload)
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_login_wrong_password(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={"email": "wrong@example.com", "name": "Wrong", "password": "Correct1!"},
    )
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "wrong@example.com", "password": "BadPassword"},
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_me_without_token(client: AsyncClient) -> None:
    resp = await client.get("/api/v1/auth/me")
    assert resp.status_code == 401


async def test_login_and_register_bring_the_public_user(client: AsyncClient) -> None:
    account = {"email": "one@wallo.com", "name": "One", "password": "Secret-123"}
    registered = (await client.post("/api/v1/auth/register", json=account)).json()
    logged_in = (await client.post("/api/v1/auth/login", json=account)).json()

    for body in (registered, logged_in):
        headers = {"Authorization": f"Bearer {body['access_token']}"}
        me = (await client.get("/api/v1/auth/me", headers=headers)).json()
        user = logged_in["user"] if body is logged_in else registered
        assert {name: user[name] for name in me} == me
    assert "password" not in str(registered) + str(logged_in)


async def test_hashing_does_not_stop_other_requests(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """bcrypt takes some 200 ms: long enough to freeze everyone else."""
    loop_thread = threading.get_ident()
    threads: list[int] = []

    def note_thread(original: Callable[..., object]) -> Callable[..., object]:
        def wrapper(*args: object) -> object:
            threads.append(threading.get_ident())
            return original(*args)

        return wrapper

    for name in ("hash_password", "verify_password"):
        monkeypatch.setattr(service, name, note_thread(getattr(service, name)))
    account = {"email": "two@wallo.com", "name": "Two", "password": "Secret-123"}
    await client.post("/api/v1/auth/register", json=account)
    response = await client.post("/api/v1/auth/login", json=account)

    assert response.status_code == 200
    assert len(threads) == 2
    assert loop_thread not in threads


def test_bcrypt_cost_is_the_default() -> None:
    assert service.hash_password("Secret-123").split("$")[2] == "12"


async def test_email_taken_while_hashing(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = {"email": "three@wallo.com", "name": "Three", "password": "Secret-123"}
    original = service.hash_password
    responses = []

    async def register_first() -> None:
        monkeypatch.setattr(service, "hash_password", original)
        responses.append(await client.post("/api/v1/auth/register", json=account))

    loop = asyncio.get_running_loop()

    def slow_hash(password: str) -> str:
        asyncio.run_coroutine_threadsafe(register_first(), loop).result()
        return original(password)

    monkeypatch.setattr(service, "hash_password", slow_hash)
    late = await client.post("/api/v1/auth/register", json=account)

    assert responses[0].status_code == 201
    assert late.status_code == 409
