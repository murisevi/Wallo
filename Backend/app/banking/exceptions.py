class EnableBankingError(Exception):
    """Base exception for all Enable Banking errors."""


class EnableBankingAuthError(EnableBankingError):
    """JWT generation or authentication failure (401/403)."""


class EnableBankingSessionError(EnableBankingAuthError):
    """The user's consent has ended. Only authorising the bank again renews it."""


class EnableBankingAPIError(EnableBankingError):
    """Non-retryable API error (4xx other than 401/403/429)."""

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"Enable Banking API error {status_code}: {detail}")


class EnableBankingTransportError(EnableBankingError):
    """No usable answer: the provider could not be reached or what it sent is broken.

    It carries only a code. The original error can include the URL, with ids in it.
    """


class EnableBankingRateLimitError(EnableBankingError):
    """429 Too Many Requests — caller should wait and retry."""

    def __init__(self, retry_after: int | None = None) -> None:
        self.retry_after = retry_after
        msg = "Rate limited by Enable Banking"
        if retry_after is not None:
            msg += f" (retry after {retry_after}s)"
        super().__init__(msg)
