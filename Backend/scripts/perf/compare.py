"""Check that two results of ``bench.py`` hold the same answers, value by value."""

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

from scripts.perf.contracts import EMPTY_BUDGET_PATH, expected_response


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
    for key in ("p50_ms", "sql", "rows"):
        value = result.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(f"missing or invalid {key}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--only", default="", help="Substring of endpoint names")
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
        except ValueError as exc:
            parser.exit(1, f"Invalid benchmark: {exc}\n")
        # Older reports identify endpoints only by name.
        if before[name].get("path") != after[name].get("path"):
            parser.exit(1, f"{name}: endpoint path differs\n")

    failed = False
    for name in before:
        old, new = before[name], after[name]
        found = differences(old["answer"], new["answer"], "answer")
        print(
            f"{name:30}{'DIFFERENT' if found else 'equal':>10}"
            f"{old['p50_ms']:>9} -> {new['p50_ms']:<8}"
            f"sql {old['sql']} -> {new['sql']}  rows {old['rows']} -> {new['rows']}"
        )
        for line in found[:5]:
            print("   ", line)
        failed |= bool(found)
    sys.exit(int(failed))


if __name__ == "__main__":
    main()
