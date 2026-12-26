"""Check that two results of ``bench.py`` hold the same answers, value by value."""

import json
import sys
from typing import Any


def differences(before: Any, after: Any, path: str = "") -> list[str]:
    if isinstance(before, dict) and isinstance(after, dict):
        found = []
        for key in before.keys() | after.keys():
            found += differences(before.get(key), after.get(key), f"{path}.{key}")
        return found
    if isinstance(before, list) and isinstance(after, list):
        if len(before) != len(after):
            return [f"{path}: {len(before)} items, now {len(after)}"]
        found = []
        for i, (old, new) in enumerate(zip(before, after, strict=True)):
            found += differences(old, new, f"{path}[{i}]")
        return found
    return [] if before == after else [f"{path}: {before!r}, now {after!r}"]


def main() -> None:
    before, after = (
        json.load(open(name, encoding="utf-8"))["endpoints"] for name in sys.argv[1:3]
    )
    failed = False
    for name in before:
        if name not in after or before[name]["status"] == 404:
            continue
        found = differences(before[name]["answer"], after[name]["answer"])
        old, new = before[name], after[name]
        print(
            f"{name:30}{'DIFFERENT' if found else 'equal':>10}"
            f"{old['p50_ms']:>9} -> {new['p50_ms']:<8}"
            f"sql {old['sql']} -> {new['sql']}  rows {old['rows']} -> {new['rows']}"
        )
        for line in found[:5]:
            print("   ", line)
        failed |= bool(found)
    sys.exit(failed)


if __name__ == "__main__":
    main()
