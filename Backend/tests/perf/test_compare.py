import json
import sys

import pytest

from scripts.perf import compare

OK = {"status": 200, "answer": None, "p50_ms": 2.5, "sql": 1, "rows": 2}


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
