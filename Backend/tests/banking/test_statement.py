import csv
from datetime import date
from decimal import Decimal
from io import StringIO

import pytest

from app.banking.statement import Doubt, Statement, StatementError, read_statement

HEADER = ["Fecha operación", "Fecha valor", "Concepto", "Importe (EUR)", "Saldo €"]
FIRST = ["08/03/2031", "9-3-2031", "Té, frío", "\u22121.000,25 €", "9.000,00"]
SECOND = ["2031-03-08", "2031-03-09", "Viaje", "-6.00", "8994.00"]
THIRD = ["2031-03-08", "2031-03-08", "Ingreso", "10", "9004"]
LAST = ["2031-03-11T00:00:00", "2031-03-11", "Pan", "-4", "9000"]


def read(*rows: list[str], count: int = 4, header: list[str] = HEADER) -> Statement:
    source = StringIO()
    csv.writer(source).writerows([header, *rows])
    source.seek(0)
    return read_statement(
        source, currency="EUR", expected_rows=count, closing=Decimal("9000")
    )


@pytest.mark.parametrize(
    "rows",
    [
        [FIRST, SECOND, THIRD, LAST],
        [LAST, THIRD, SECOND, FIRST],
        [THIRD, FIRST, SECOND, LAST],
    ],
)
def test_statement_orders_and_text_cells(rows):
    result = read(*rows)
    assert result.opening == Decimal("10000.25")
    assert result.closing == Decimal("9000")
    row = result.rows[rows.index(FIRST)]
    assert row.number == rows.index(FIRST) + 1
    assert row.date == date(2031, 3, 8)
    assert row.value_date == date(2031, 3, 9)
    assert row.amount == Decimal("-1000.25")
    assert row.description == "Té, frío"


def test_serial_dates():
    row = read(["45000", "45001.0", "Abono", "1", "9000"], count=1).rows[0]
    assert row.date == date(2023, 3, 15)
    assert row.value_date == date(2023, 3, 16)


@pytest.mark.parametrize(
    "header", [HEADER[:4], HEADER[::-1], [*HEADER[:4], "Saldo GBP"]]
)
def test_wrong_columns(header):
    with pytest.raises(StatementError, match="Columnas"):
        read(FIRST, SECOND, THIRD, LAST, header=header)


@pytest.mark.parametrize(
    "rows, reason, where",
    [
        ([], "número", ()),
        ([SECOND, THIRD, LAST], "número", ()),
        ([THIRD, FIRST, FIRST, LAST], "repetida", (2, 3)),
        ([FIRST, SECOND, LAST, THIRD], "desordenadas", ()),
        ([FIRST, SECOND, THIRD, [*LAST[:-1], "100"]], "encadenan", (4,)),
        ([FIRST, SECOND, THIRD, [*LAST[:3], "-5", "8999"]], "final", ()),
        ([FIRST, SECOND, LAST[:-1], THIRD], "ilegible", (3,)),
        ([FIRST, SECOND, THIRD, [*LAST, "extra"]], "ilegible", (4,)),
    ],
)
def test_invalid_statement(rows, reason, where):
    with pytest.raises(StatementError, match=reason) as error:
        read(*rows)
    assert error.value.code == "statement"
    assert error.value.doubts == ((Doubt(where),) if where else ())


@pytest.mark.parametrize(
    "index, value",
    [
        (0, "31/02/2031"),
        (1, ""),
        (2, " "),
        (3, "9,999"),
        (3, "-7.568"),
        (3, "5 GBP"),
        (3, "7.4,00"),
        (4, "privado123"),
        (4, "NaN"),
    ],
)
def test_unreadable_values_are_private(index, value):
    bad = LAST.copy()
    bad[index] = value
    with pytest.raises(StatementError) as error:
        read(FIRST, SECOND, THIRD, bad)
    assert str(error.value) == "Hay una fila ilegible."
    assert error.value.__suppress_context__


def test_bad_csv():
    with pytest.raises(StatementError, match="ilegible"):
        read_statement(
            [",".join(HEADER), '"incompleto'],
            currency="EUR",
            expected_rows=1,
            closing=Decimal(0),
        )


REVERSE = [*SECOND[:2], "Devolución", "6", "9000"]


def test_closing_must_not_resolve_ambiguous_opening():
    with pytest.raises(StatementError, match="no es único"):
        read(SECOND, REVERSE, count=2)


def test_later_day_resolves_first_days_opening():
    last = [*LAST[:3], "6", "9000"]
    assert read(SECOND, REVERSE, last, count=3).opening == Decimal("8994")


def test_disconnected_cycle_even_when_the_total_balances():
    with pytest.raises(StatementError, match="encadenan"):
        read(SECOND, REVERSE, [*THIRD[:3], "1", "2"], count=3)


def test_connected_edges_but_no_trail():
    with pytest.raises(StatementError, match="encadenan"):
        read(SECOND, [*THIRD[:3], "-10", "8990"], count=2)
