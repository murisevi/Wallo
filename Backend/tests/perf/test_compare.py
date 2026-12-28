import json
import sys

import pytest

from scripts.perf import compare
from scripts.perf.contracts import (
    MIN_SAMPLES,
    OLD_SEARCH_PATH,
    SEARCH_BODY,
    SEARCH_PATH,
    summary,
)

OK = {"status": 200, "answer": None, "p50_ms": 2.5, "sql": 1, "rows": 2}


def _full(samples=None, **changes):
    """A report of the current bench.py, whose p50 and p95 come from its samples."""
    samples = samples or [10.0] * MIN_SAMPLES
    return {
        **OK,
        "method": "GET",
        "path": "/a",
        "body": None,
        "bytes": 4,
        "sql_ms": 0.5,
        "samples_ms": samples,
        **summary(samples),
        **changes,
    }


OLD_SEARCH = _full(path=OLD_SEARCH_PATH)
NEW_SEARCH = _full(method="POST", path=SEARCH_PATH, body=SEARCH_BODY)


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    def invoke(before, after, *args):
        argv = ["compare"]
        for name, data in [("before", before), ("after", after)]:
            path = tmp_path / f"{name}.json"
            path.write_text(json.dumps({"endpoints": data}), encoding="utf-8")
            argv.append(str(path))
        monkeypatch.setattr(sys, "argv", [*argv, *args])
        with pytest.raises(SystemExit) as e:
            compare.main()
        output = capsys.readouterr()
        assert "private-value" not in output.out + output.err
        return e.value.code, output.out + output.err

    return invoke


def test_legacy_reports_ignore_timing_and_sql_changes(run):
    code, output = run({"a": OK}, {"a": {**OK, "p50_ms": 0.1, "sql": 0}})
    assert code == 0
    assert "equal" in output
    assert "sql 1 -> 0" in output


def test_only_the_expected_empty_budget_result_can_be_a_404(run):
    row = {
        **OK,
        "path": "/budgets/copy-source?month=1&year=2001",
        "status": 404,
        "answer": {"detail": "No previous budgets found"},
    }
    valid = {"budgets_copy_empty": row}
    assert run(valid, valid)[0] == 0
    for change in (
        {"answer": {"detail": "Not Found"}},
        {"status": 200},
        {"path": "/other"},
    ):
        invalid = {"budgets_copy_empty": {**row, **change}}
        assert run(invalid, invalid)[0] == 1


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ({}, {}),
        ({"a": OK}, {}),
        ({"a": OK}, {"b": OK}),
        ({"a": OK}, {"a": OK, "b": OK}),
        ({"a": OK, "b": OK}, {"a": OK}),
        ({"a": OK}, {"a": {**OK, "path": "/a"}}),
        ({"a": {**OK, "path": "/a?page=1"}}, {"a": {**OK, "path": "/a?page=2"}}),
    ],
)
def test_rejects_empty_or_different_routes(run, before, after):
    code, output = run(before, after)
    assert code == 1
    assert "equal" not in output


def test_explicit_selection_must_be_nonempty_and_match_on_both_sides(run):
    report = {**OK, "path": "/reports"}
    before = {"reports": report, "other": OK}
    after = {"reports": report}
    assert run(before, after, "--only", "report")[0] == 0
    assert run(before, after, "--only", "xyz")[0] == 1
    assert run(before, {**after, "reports_extra": OK}, "--only", "report")[0] == 1


@pytest.mark.parametrize(
    ("old", "new"), [(200, 500), (404, 200), (404, 404), (200, 201)]
)
def test_http_failures_never_compare_equal(run, old, new):
    code, output = run({"a": {**OK, "status": old}}, {"a": {**OK, "status": new}})
    assert code == 1
    assert "HTTP" in output
    assert "equal" not in output


@pytest.mark.parametrize("key", list(OK))
def test_rejects_missing_required_fields_even_if_missing_on_both_sides(run, key):
    row = OK.copy()
    del row[key]
    code, output = run({"a": row}, {"a": row})
    assert code == 1
    assert "equal" not in output


@pytest.mark.parametrize(
    "bad", [None, [], {"a": None}, {"a": {**OK, "sql": "private-value"}}]
)
def test_rejects_malformed_reports_without_dumping_values(run, bad):
    code, output = run(bad, bad)
    assert code == 1
    assert "Traceback" not in output


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ({"field": None}, {}),
        ({}, {"field": None}),
        ({"field": True}, {"field": 1}),
        ({"field": "private-value"}, {"field": "new"}),
    ],
)
def test_nested_differences_identify_location_without_values(run, before, after):
    code, output = run(
        {"a": {**OK, "answer": [before]}}, {"a": {**OK, "answer": [after]}}
    )
    assert code == 1
    assert "DIFFERENT" in output
    assert "answer[0].field" in output


def test_limits_accept_complete_reports_within_the_margin(run):
    after = _full([14.0] * MIN_SAMPLES)
    code, output = run({"a": _full()}, {"a": after}, "--check-limits")
    assert code == 0
    assert "equal" in output


def test_limits_reject_a_slower_tail_with_the_same_median(run):
    before = [15.0] * 90 + [40.0] * 10
    after = [15.0] * 90 + [400.0] * 10
    reports = {"a": _full(before)}, {"a": _full(after)}
    assert run(*reports)[0] == 0
    code, output = run(*reports, "--check-limits")
    assert code == 1
    assert "SLOW" in output
    assert "p95 regression: 40.0 -> 400.0 ms" in output
    assert "p50 regression" not in output


@pytest.mark.parametrize("old_side", [True, False])
@pytest.mark.parametrize(
    "key", ["p95_ms", "sql_ms", "bytes", "samples_ms", "method", "path", "body"]
)
def test_limits_need_every_metric_on_both_sides(run, key, old_side):
    partial = _full()
    del partial[key]
    reports = [{"a": partial}, {"a": _full()}]
    if not old_side:
        reports.reverse()
    code, output = run(*reports, "--check-limits")
    assert code == 1
    assert "Invalid benchmark" in output
    assert key in output


@pytest.mark.parametrize(
    "bad",
    [
        _full([10.0] * (MIN_SAMPLES - 1)),
        _full(samples_ms=[]),
        _full(samples_ms=MIN_SAMPLES),
        _full(samples_ms=["private-value"] * MIN_SAMPLES),
        _full(samples_ms=[float("nan")] * MIN_SAMPLES),
        _full(p95_ms=1.0),
        _full(p50_ms=1.0),
    ],
)
def test_limits_need_samples_that_give_the_percentiles(run, bad):
    assert run({"a": bad}, {"a": bad})[0] == 0
    assert run({"a": bad}, {"a": bad}, "--check-limits")[0] == 1


def test_older_reports_still_compare_with_new_ones(run):
    legacy = {**OK, "path": "/a", "p95_ms": 3.0}
    assert run({"a": legacy}, {"a": _full()})[0] == 0
    assert run({"a": legacy}, {"a": _full()}, "--check-limits")[0] == 1


@pytest.mark.parametrize("value", ["nan", "inf", "-1", "x"])
@pytest.mark.parametrize("option", ["--abs-ms", "--pct"])
def test_rejects_margins_that_would_disable_the_limits(run, option, value):
    code, _ = run({"a": _full()}, {"a": _full()}, "--check-limits", f"{option}={value}")
    assert code == 2


def test_shows_the_change_in_sql_and_rows(run):
    code, output = run({"a": _full()}, {"a": _full(sql=4, rows=2)})
    assert code == 0
    assert "sql 1 -> 4 (+3)" in output
    assert "rows 2 -> 2\n" in output


@pytest.mark.parametrize("flags", [[], ["--check-limits"]])
def test_search_may_move_from_get_to_post_only_when_asked(run, flags):
    reports = {"transactions_search": OLD_SEARCH}, {"transactions_search": NEW_SEARCH}
    assert run(*reports, *flags)[0] == 1
    assert run(*reports, "--allow-path-change", *flags)[0] == 0


def test_search_of_an_older_report_may_move_to_post(run):
    legacy = {**OK, "path": OLD_SEARCH_PATH}
    reports = {"transactions_search": legacy}, {"transactions_search": NEW_SEARCH}
    assert run(*reports, "--allow-path-change")[0] == 0


def test_moved_search_must_give_the_same_answer(run):
    old = {"transactions_search": {**OLD_SEARCH, "answer": {"total": 1}}}
    new = {"transactions_search": {**NEW_SEARCH, "answer": {"total": 2}}}
    code, output = run(old, new, "--allow-path-change")
    assert code == 1
    assert "DIFFERENT" in output


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("a", OLD_SEARCH, NEW_SEARCH),
        ("a", _full(), _full(path="/b")),
        ("transactions_search", NEW_SEARCH, OLD_SEARCH),
        ("transactions_search", OLD_SEARCH, {**NEW_SEARCH, "path": "/other"}),
        ("transactions_search", OLD_SEARCH, {**NEW_SEARCH, "method": "GET"}),
        ("transactions_search", OLD_SEARCH, {**NEW_SEARCH, "body": {"page": 1}}),
        ("transactions_search", {**OLD_SEARCH, "path": "/transactions/"}, NEW_SEARCH),
        ("transactions_search", NEW_SEARCH, {**NEW_SEARCH, "body": {"page": 2}}),
    ],
)
def test_allowing_the_move_accepts_no_other_change(run, name, old, new):
    code, output = run({name: old}, {name: new}, "--allow-path-change")
    assert code == 1
    assert "equal" not in output


@pytest.mark.parametrize(
    ("name", "request_"),
    [
        ("a", {"method": None}),
        ("a", {"method": "PUT"}),
        ("a", {"method": ["GET"]}),
        ("a", {"body": {"page": 1}}),
        ("a", {"body": "private-value"}),
        ("a", {"method": "POST"}),
        ("a", {"method": "POST", "body": {}}),
        ("a", {"method": "POST", "body": ["private-value"]}),
        ("transactions_search", {"path": SEARCH_PATH, "method": None}),
        ("transactions_search", {"path": SEARCH_PATH, "method": "POST"}),
        (
            "transactions_search",
            {"path": SEARCH_PATH, "method": "POST", "body": {"search": "other"}},
        ),
    ],
)
def test_limits_need_a_complete_request_even_if_equal_on_both_sides(
    run, name, request_
):
    report = {name: _full(**request_)}
    assert run(report, report)[0] == 0
    code, output = run(report, report, "--check-limits")
    assert code == 1
    assert "invalid method, path or body" in output


def test_limits_accept_a_complete_post(run):
    report = {"a": _full(method="POST", body={"page": 1})}
    assert run(report, report, "--check-limits")[0] == 0
    search = {"transactions_search": NEW_SEARCH}
    assert run(search, search, "--check-limits")[0] == 0
