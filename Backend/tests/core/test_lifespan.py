"""What the server starts when it cannot use the provider of the banks."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.banking.exceptions import EnableBankingAuthError
from app.config import settings
from app.main import app, lifespan


async def test_banking_maintenance_runs_without_a_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The references of unfinished connections must expire anyway."""
    monkeypatch.setattr(settings, "wallo_isolated_demo", False)
    monkeypatch.setattr(settings, "enable_banking_environment", "sandbox")
    monkeypatch.setattr(settings, "banking_auto_sync", True)
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")  # Refused
    session_factory = MagicMock()
    session_factory.return_value.__aenter__ = AsyncMock()
    session_factory.return_value.__aexit__ = AsyncMock(return_value=False)
    started = asyncio.Event()
    received: list[tuple[Any, Any]] = []

    async def maintenance(factory: Any, eb_client: Any) -> None:
        received.append((factory, eb_client))
        started.set()

    daily = AsyncMock()
    with (
        patch("app.config.Settings.check_enable_banking"),
        patch(
            "app.banking.client.EnableBankingClient",
            side_effect=EnableBankingAuthError("no key"),
        ),
        patch("app.banking.sync.run_banking_maintenance", maintenance),
        patch("app.banking.sync.run_daily_syncs", daily),
        patch("app.categories.merchant_profiles.run_merchant_profiles", AsyncMock()),
        patch("app.categories.quality.run_quality_checks", AsyncMock()),
        patch("app.exchange_rates.service.run_rate_updates", AsyncMock()),
        patch("app.database.AsyncSessionLocal", session_factory),
        patch(
            "app.categories.seed.seed_default_categories", AsyncMock(return_value={})
        ),
        patch("app.main.engine", MagicMock(dispose=AsyncMock())),
    ):
        async with lifespan(app):
            await asyncio.wait_for(started.wait(), timeout=5)

    assert received == [(session_factory, None)]
    daily.assert_not_called()
