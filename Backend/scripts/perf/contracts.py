"""Expected HTTP results for the synthetic benchmark dataset."""

EMPTY_BUDGET_PATH = "/budgets/copy-source?month=1&year=2001"


def expected_response(path: str, status: int, answer: object) -> bool:
    # This case measures the six-month search when no previous budget exists.
    if path == EMPTY_BUDGET_PATH:
        return status == 404 and answer == {"detail": "No previous budgets found"}
    return status == 200
