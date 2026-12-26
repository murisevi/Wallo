"""scikit-learn and pandas must only be loaded when the ML layer is really used."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pandas as pd
import pytest

from app.categories import ml_categorizer, service
from app.categories.ml_categorizer import TransactionCategorizer
from app.transactions.models import Transaction

BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture
def model_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Point the service at an empty temporary model dir, with nothing loaded yet."""
    paths = (tmp_path / "model.joblib", tmp_path / "encoder.joblib")
    monkeypatch.setattr(ml_categorizer, "MODEL_PATH", paths[0])
    monkeypatch.setattr(ml_categorizer, "ENCODER_PATH", paths[1])
    monkeypatch.setattr(service, "_categorizer", None)
    return paths


@pytest.fixture
def trained() -> TransactionCategorizer:
    rows = [
        {"description": "MERCADONA", "amount": -45.0, "category": "Alimentación"},
        {"description": "REPSOL", "amount": -55.0, "category": "Transporte"},
        {"description": "NOMINA EMPRESA", "amount": 2200.0, "category": "Nómina"},
    ]
    categorizer = TransactionCategorizer()
    categorizer.train(pd.DataFrame(rows * 5))
    return categorizer


def test_app_import_and_missing_model_do_not_load_ml_libraries(tmp_path: Path) -> None:
    """Needs a clean interpreter: this test process has already imported pandas."""
    code = """
import sys
from pathlib import Path
import app.main
from app.categories import ml_categorizer, service, tasks

def loaded():
    return sorted({"sklearn", "scipy", "pandas"} & set(sys.modules))

assert loaded() == [], f"app import loads {loaded()}"
ml_categorizer.MODEL_PATH = Path(sys.argv[1]) / "missing.joblib"
assert service.get_categorizer().is_trained is False
assert loaded() == [], f"missing model loads {loaded()}"
"""
    result = subprocess.run(  # noqa: S603 - fixed interpreter and code
        [sys.executable, "-c", code, str(tmp_path)],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr


def test_saved_model_loads_with_identical_predictions(
    model_paths: tuple[Path, Path], trained: TransactionCategorizer
) -> None:
    trained.save()

    loaded = service.get_categorizer()

    assert loaded.is_trained
    for description, amount in (("MERCADONA", -45.0), ("NOMINA EMPRESA", 2200.0)):
        assert loaded.predict_with_margin(
            description, amount
        ) == trained.predict_with_margin(description, amount)


def test_corrupt_model_falls_back_and_reload_recovers(
    model_paths: tuple[Path, Path], trained: TransactionCategorizer
) -> None:
    model_paths[0].write_bytes(b"not a joblib file")
    assert service.get_categorizer().is_trained is False

    trained.save()
    service.reload_categorizer()

    assert service.get_categorizer().is_trained is True


def test_untrained_categorizer_refuses_to_save() -> None:
    with pytest.raises(RuntimeError):
        TransactionCategorizer().save()


def test_concurrent_first_use_loads_once(model_paths: tuple[Path, Path]) -> None:
    def slow_load() -> TransactionCategorizer:
        time.sleep(0.05)
        return TransactionCategorizer()

    with (
        patch.object(TransactionCategorizer, "load", side_effect=slow_load) as load,
        ThreadPoolExecutor(4) as pool,
    ):
        results = list(pool.map(lambda _: service.get_categorizer(), range(4)))

    assert load.call_count == 1
    assert all(result is results[0] for result in results)


async def test_first_use_loads_the_model_outside_the_event_loop(
    model_paths: tuple[Path, Path],
) -> None:
    threads: list[threading.Thread] = []

    def record_thread() -> TransactionCategorizer:
        threads.append(threading.current_thread())
        return TransactionCategorizer()

    transaction = Transaction(
        id=uuid.uuid4(), description="ZZQX 0001 WVYK", amount=Decimal("-12.50")
    )
    with (
        patch.object(TransactionCategorizer, "load", side_effect=record_thread),
        patch.object(
            service,
            "_load_catalogue",
            AsyncMock(return_value=service._Catalogue({}, {}, {})),
        ),
    ):
        await service.categorize_transaction(AsyncMock(), transaction, uuid.uuid4())

    assert len(threads) == 1
    assert threads[0] is not threading.current_thread()
    assert transaction.category_id is None


def test_missing_encoder_does_not_load_ml_libraries(tmp_path: Path) -> None:
    """Missing encoder.joblib must fail before importing joblib/sklearn."""
    (tmp_path / "model.joblib").write_bytes(b"placeholder")
    code = """
import sys
from pathlib import Path
from app.categories import ml_categorizer, service

ml_categorizer.MODEL_PATH = Path(sys.argv[1]) / "model.joblib"
ml_categorizer.ENCODER_PATH = Path(sys.argv[1]) / "encoder.joblib"
assert service.get_categorizer().is_trained is False
loaded = sorted({"joblib", "sklearn", "scipy", "pandas"} & set(sys.modules))
assert loaded == [], f"missing encoder loaded {loaded}"
"""
    result = subprocess.run(  # noqa: S603 - fixed interpreter and code
        [sys.executable, "-c", code, str(tmp_path)],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr


async def test_first_use_calls_get_categorizer_once(
    model_paths: tuple[Path, Path],
) -> None:
    transaction = Transaction(
        id=uuid.uuid4(), description="ZZQX 0002 WVYK", amount=Decimal("-9.50")
    )
    with (
        patch.object(
            service, "get_categorizer", return_value=TransactionCategorizer()
        ) as getter,
        patch.object(
            service,
            "_load_catalogue",
            AsyncMock(return_value=service._Catalogue({}, {}, {})),
        ),
    ):
        await service.categorize_transaction(AsyncMock(), transaction, uuid.uuid4())

    assert getter.call_count == 1
