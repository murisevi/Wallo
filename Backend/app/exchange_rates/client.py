"""Reference rates of the European Central Bank: free, without a key."""

import csv
import io
import zipfile
from datetime import date
from decimal import Decimal
from typing import NamedTuple

import httpx

HISTORY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip"
TIMEOUT_SECONDS = 60.0

# Older than any movement the banks send: open banking started in 2018.
HISTORY_FROM = date(2015, 1, 1)


class DailyRate(NamedTuple):
    currency: str
    day: date
    rate: Decimal


async def download_history(transport: httpx.AsyncBaseTransport | None = None) -> bytes:
    """The rates of every day since 1999, in a file of some 650 KB."""
    async with httpx.AsyncClient(
        timeout=TIMEOUT_SECONDS, transport=transport
    ) as client:
        response = await client.get(HISTORY_URL)
        response.raise_for_status()
        return response.content


def parse_history(content: bytes) -> list[DailyRate]:
    """Rates since HISTORY_FROM of the currencies that the ECB still publishes.

    It stops publishing some, such as the rouble in 2022. Their last rate would be
    taken as the current one. Raises ValueError if the file is not as expected.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            text = archive.read(archive.namelist()[0]).decode()
    except (zipfile.BadZipFile, IndexError) as exc:
        raise ValueError("The ECB did not send a ZIP file with the rates") from exc

    # One row per day, the newest first, and one column per currency.
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or "Date" not in rows[0]:
        raise ValueError("The rates of the ECB have changed their format")

    def published(row: dict[str, str]) -> dict[str, Decimal]:
        return {
            currency: Decimal(value)
            for currency, value in row.items()
            # Each line ends with a comma, which adds a column without a name.
            if currency not in ("", "Date") and value not in ("", "N/A")
        }

    current = published(rows[0]).keys()
    return [
        DailyRate(currency, day, rate)
        for row in rows
        if (day := date.fromisoformat(row["Date"])) >= HISTORY_FROM
        for currency, rate in published(row).items()
        if currency in current
    ]
