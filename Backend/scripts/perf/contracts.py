"""What ``bench.py`` measures and ``compare.py`` accepts, shared by both."""

import statistics
from collections.abc import Sequence
from typing import Any

EMPTY_BUDGET_PATH = "/budgets/copy-source?month=1&year=2001"

# Warm samples of each endpoint that a p95 needs to mean something.
MIN_SAMPLES = 100

SEARCH_PATH = "/transactions/search"
SEARCH_BODY = {"page": 1, "page_size": 20, "search": "mercadona"}
OLD_SEARCH_PATH = "/transactions/?page=1&page_size=20&search=mercadona"

# The only requests that changed on purpose: (old GET path, new POST path and body).
# Both ask for the same rows, so their answers must still be equal.
MIGRATIONS = {"transactions_search": (OLD_SEARCH_PATH, SEARCH_PATH, SEARCH_BODY)}


def expected_response(path: str, status: int, answer: object) -> bool:
    # This case measures the six-month search when no previous budget exists.
    if path == EMPTY_BUDGET_PATH:
        return status == 404 and answer == {"detail": "No previous budgets found"}
    return status == 200


def summary(samples_ms: Sequence[float]) -> dict[str, float]:
    """The p50 and p95 of a report, always taken from the samples it saves."""
    ordered = sorted(samples_ms)
    p95 = ordered[min(int(len(ordered) * 0.95), len(ordered) - 1)]
    return {"p50_ms": round(statistics.median(ordered), 2), "p95_ms": round(p95, 2)}


def complete_request(name: str, result: dict[str, Any]) -> bool:
    """Whether a report says exactly what was asked, as the current bench.py does."""
    method, path, body = (result.get(key) for key in ("method", "path", "body"))
    if name in MIGRATIONS:
        old_path, new_path, new_body = MIGRATIONS[name]
        return (method, path, body) in (
            ("GET", old_path, None),
            ("POST", new_path, new_body),
        )
    if not isinstance(path, str) or not path.startswith("/"):
        return False
    if method == "GET":
        return body is None
    return method == "POST" and isinstance(body, dict) and bool(body)


def same_request(
    name: str, old: dict[str, Any], new: dict[str, Any], *, allow_migration: bool
) -> bool:
    if old.get("path") == new.get("path"):
        # Older reports did not save the method nor the body.
        return all(
            old[key] == new[key]
            for key in ("method", "body")
            if key in old and key in new
        )
    if not allow_migration or name not in MIGRATIONS:
        return False
    old_path, path, body = MIGRATIONS[name]
    before = (old.get("method", "GET"), old.get("path"), old.get("body"))
    after = (new.get("method"), new.get("path"), new.get("body"))
    return before == ("GET", old_path, None) and after == ("POST", path, body)
