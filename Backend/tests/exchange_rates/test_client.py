"""The file with the rates of the ECB: what is read from it and what is rejected."""

import io
import zipfile
from datetime import date
from decimal import Decimal

import httpx
import pytest

from app.exchange_rates.client import (
    HISTORY_URL,
    DailyRate,
    download_history,
    parse_history,
)

# Every line ends with a comma, as in the real file.
HISTORY = """\
Date,USD,DKK,RUB,BGN,
2026-12-24,1.0695,7.4748,N/A,N/A,
2026-12-23,1.0678,7.4756,N/A,,
2022-03-01,1.1162,7.4394,117.201,1.9558,
2014-12-31,1.2141,7.4453,72.337,1.9558,
"""


def zipped(text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("eurofxref-hist.csv", text)
    return buffer.getvalue()


def test_reads_the_currencies_still_published_since_2015() -> None:
    assert parse_history(zipped(HISTORY)) == [
        DailyRate("USD", date(2026, 12, 24), Decimal("1.0695")),
        DailyRate("DKK", date(2026, 12, 24), Decimal("7.4748")),
        DailyRate("USD", date(2026, 12, 23), Decimal("1.0678")),
        DailyRate("DKK", date(2026, 12, 23), Decimal("7.4756")),
        DailyRate("USD", date(2022, 3, 1), Decimal("1.1162")),
        DailyRate("DKK", date(2022, 3, 1), Decimal("7.4394")),
    ]


@pytest.mark.parametrize(
    "content",
    [b"<html>Maintenance</html>", zipped(""), zipped("Day,USD\n2026-12-24,1.07\n")],
)
def test_rejects_a_file_that_is_not_the_expected_one(content: bytes) -> None:
    with pytest.raises(ValueError, match="ECB"):
        parse_history(content)


async def test_downloads_the_history() -> None:
    urls = []

    def answer(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(200, content=b"file")

    assert await download_history(httpx.MockTransport(answer)) == b"file"
    assert urls == [HISTORY_URL]


async def test_a_failed_download_is_an_error() -> None:
    down = httpx.MockTransport(lambda _: httpx.Response(503))
    with pytest.raises(httpx.HTTPStatusError):
        await download_history(down)
