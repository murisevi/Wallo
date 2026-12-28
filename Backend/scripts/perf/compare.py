"""Check that two results of ``bench.py`` hold the same answers, value by value.

    python -m scripts.perf.compare before.json after.json [--check-limits]

Timings, SQL statements and rows are only shown, so reports of older versions of
``bench.py`` still compare. ``--check-limits`` also fails when an endpoint is slower,
and rejects reports that do not hold every metric and enough samples to prove it.
"""

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

from scripts.perf.contracts import (
    EMPTY_BUDGET_PATH,
    MIN_SAMPLES,
    complete_request,
    expected_response,
    same_request,
    summary,
)

METRICS = ("p50_ms", "sql", "rows")
# Added to the reports later: optional unless the limits are checked.
LATER_METRICS = ("p95_ms", "sql_ms", "bytes")


def differences(before: Any, after: Any, path: str = "") -> list[str]:
    if isinstance(before, dict) and isinstance(after, dict):
        found = []
        for key in sorted(before.keys() | after.keys()):
            child = f"{path}.{key}"
            if key not in before:
                found.append(f"{child}: added")
            elif key not in after:
                found.append(f"{child}: removed")
            else:
                found += differences(before[key], after[key], child)
        return found
    if isinstance(before, list) and isinstance(after, list):
        if len(before) != len(after):
            return [f"{path}: {len(before)} items, now {len(after)}"]
        found = []
        for i, (old, new) in enumerate(zip(before, after, strict=True)):
            found += differences(old, new, f"{path}[{i}]")
        return found
    if isinstance(before, bool) != isinstance(after, bool) or before != after:
        return [f"{path}: value changed"]
    return []


def _read(file: Path, only: str) -> dict[str, Any]:
    with file.open(encoding="utf-8") as stream:
        report = json.load(stream)
    if not isinstance(report, dict) or not isinstance(report.get("endpoints"), dict):
        raise ValueError("invalid report")
    return {k: v for k, v in report["endpoints"].items() if only in k}


def _is_metric(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _validate(name: str, result: Any) -> None:
    if not name.strip() or not isinstance(result, dict) or "answer" not in result:
        raise ValueError("invalid endpoint or missing answer")
    status = result.get("status")
    if type(status) is not int:
        raise ValueError("missing or invalid HTTP status")
    if "path" in result and (
        not isinstance(result["path"], str) or not result["path"].startswith("/")
    ):
        raise ValueError("invalid endpoint path")
    path = result.get("path", "")
    if (path == EMPTY_BUDGET_PATH) != (name == "budgets_copy_empty"):
        raise ValueError("missing or incorrect empty-budget path")
    if not expected_response(path, status, result["answer"]):
        raise ValueError(f"{name} returned unexpected HTTP {status}")
    for key in METRICS:
        if not _is_metric(result.get(key)):
            raise ValueError(f"missing or invalid {key}")
    for key in LATER_METRICS:
        if key in result and not _is_metric(result[key]):
            raise ValueError(f"invalid {key}")


def _validate_evidence(name: str, result: dict[str, Any]) -> None:
    """Reject a valid report that cannot prove its p50 and p95."""
    for key in ("method", "path", "body", *LATER_METRICS):
        if key not in result:
            raise ValueError(f"{name} has no {key}, needed to check limits")
    if not complete_request(name, result):
        raise ValueError(f"{name} has an invalid method, path or body")
    samples = result.get("samples_ms")
    if not isinstance(samples, list) or not all(map(_is_metric, samples)):
        raise ValueError(f"{name} has missing or invalid samples_ms")
    if len(samples) < MIN_SAMPLES:
        raise ValueError(
            f"{name} has {len(samples)} samples, {MIN_SAMPLES} needed to check limits"
        )
    if any(result[key] != value for key, value in summary(samples).items()):
        raise ValueError(f"{name} has a p50 or p95 that its samples do not give")


def _exceeds_limit(old_ms: float, new_ms: float, abs_ms: float, pct: float) -> bool:
    return new_ms > old_ms + max(abs_ms, old_ms * pct)


def _change(label: str, old: float, new: float) -> str:
    return f"{label} {old} -> {new}" + (f" ({new - old:+})" if new != old else "")


def _tolerance(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError("must be zero or more")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--only", default="", help="Substring of endpoint names")
    parser.add_argument(
        "--check-limits",
        action="store_true",
        help="Fail when p50 or p95 exceeds baseline + the larger of --abs-ms and "
        "--pct, or when a report cannot prove them",
    )
    parser.add_argument(
        "--abs-ms", type=_tolerance, default=5.0, help="default: %(default)s"
    )
    parser.add_argument(
        "--pct", type=_tolerance, default=0.05, help="fraction, default: %(default)s"
    )
    parser.add_argument(
        "--allow-path-change",
        action="store_true",
        help="Accept the search moving from GET to POST, and no other change",
    )
    args = parser.parse_args()
    try:
        before = _read(args.before, args.only)
        after = _read(args.after, args.only)
    except (OSError, ValueError):
        parser.exit(1, "Could not read benchmark reports with endpoints.\n")
    if not before or not after:
        parser.exit(1, "No endpoints selected in one or both reports.\n")
    if before.keys() != after.keys():
        missing = sorted(before.keys() ^ after.keys())
        parser.exit(1, f"Endpoints differ: {', '.join(missing)}\n")

    # Validate both sets before printing any equivalence or timings.
    for name in before:
        try:
            _validate(name, before[name])
            _validate(name, after[name])
            if args.check_limits:
                _validate_evidence(name, before[name])
                _validate_evidence(name, after[name])
        except ValueError as exc:
            parser.exit(1, f"Invalid benchmark: {exc}\n")
        # Older reports identify endpoints only by name.
        if not same_request(
            name, before[name], after[name], allow_migration=args.allow_path_change
        ):
            parser.exit(1, f"{name}: endpoint path, method or body differs\n")

    failed = False
    for name in before:
        old, new = before[name], after[name]
        found = differences(old["answer"], new["answer"], "answer")
        perf_issues: list[str] = []
        if args.check_limits:
            for key in ("p50_ms", "p95_ms"):
                if _exceeds_limit(old[key], new[key], args.abs_ms, args.pct):
                    perf_issues.append(
                        f"{key[:3]} regression: {old[key]} -> {new[key]} ms"
                    )
        p95_col = (
            f" p95 {old['p95_ms']:>6} -> {new['p95_ms']:<6}"
            if "p95_ms" in old and "p95_ms" in new
            else ""
        )
        status_label = "DIFFERENT" if found else "SLOW" if perf_issues else "equal"
        print(
            f"{name:30}{status_label:>10}"
            f"{old['p50_ms']:>9} -> {new['p50_ms']:<8}{p95_col}"
            f" {_change('sql', old['sql'], new['sql'])}"
            f"  {_change('rows', old['rows'], new['rows'])}"
        )
        for line in found[:5]:
            print("   ", line)
        for line in perf_issues:
            print("   ", line)
        failed |= bool(found) or bool(perf_issues)
    sys.exit(int(failed))


if __name__ == "__main__":
    main()
