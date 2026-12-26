"""Check a real Interactive Brokers Flex query against what Wallo assumes.

Prints structure only: sections, row counts, empty fields, dates and yes/no checks.
It never prints amounts, symbols or identifiers, and does not save the statement.

Usage, from Backend/:  python -m scripts.check_flex_query
"""

import asyncio
import getpass
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from decimal import Decimal
from xml.etree import ElementTree

from app.investments.exceptions import FlexError
from app.investments.flex_client import FlexClient
from app.investments.flex_parser import ParsedStatement, parse_statement

Fetch = Callable[[str, str, date, date], Awaitable[bytes]]

WINDOW_DAYS = 365
# Largest accepted gap between both returns, in percentage points.
MAX_TWR_GAP = Decimal("0.1")
_ZERO = Decimal(0)


def last_business_day(before: date) -> date:
    day = before - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def describe_xml(root: ElementTree.Element) -> None:
    """Sections as they arrive, before any interpretation (S3)."""
    for number, statement in enumerate(root.iter("FlexStatement"), start=1):
        print(f"  Cuenta {number}:")
        for section in statement:
            rows = list(section) or ([section] if section.attrib else [])
            if not rows:
                print(f"    {section.tag}: etiqueta vacía")
                continue
            levels = sorted({row.get("levelOfDetail", "") for row in rows} - {""})
            detail = f", niveles {'/'.join(levels)}" if levels else ""
            print(f"    {section.tag}: {len(rows)} filas{detail}")
            names = sorted({name for row in rows for name in row.attrib})
            empty = [n for n in names if not any(row.get(n) for row in rows)]
            if empty:
                print(f"      siempre vacíos: {', '.join(empty)}")


def _flows_by_nav_day(st: ParsedStatement, nav_days: list[date]) -> dict[date, Decimal]:
    """Money in and out, moved to the next day with a value if there was none."""
    flows: defaultdict[date, Decimal] = defaultdict(Decimal)
    for m in st.cash_movements:
        position = bisect_left(nav_days, m.report_date)
        if m.kind in ("deposit_withdrawal", "asset_transfer") and position < len(
            nav_days
        ):
            flows[nav_days[position]] += m.amount * m.fx_rate_to_base
    return flows


def check_return(st: ParsedStatement, starting_value: Decimal) -> None:
    """Compare the computed return with the reported one (S2, S4)."""
    navs = sorted(
        (n for n in st.navs if n.report_date >= st.from_date),
        key=lambda n: n.report_date,
    )
    flows = _flows_by_nav_day(st, [n.report_date for n in navs])
    previous, growth, on_time = starting_value, Decimal(1), 0
    for nav in navs:
        flow = flows.get(nav.report_date, _ZERO)
        if flow and abs(nav.total - previous - flow) < abs(flow) / 2:
            on_time += 1
        if previous + flow > 0:
            growth *= nav.total / (previous + flow)
        previous = nav.total
    moved = sum(1 for flow in flows.values() if flow)
    print(f"    S4 días con aportaciones que cuadran con el valor: {on_time}/{moved}")
    if st.reported_twr is None:
        print("    S2 TWR: IBKR no la informa")
        return
    computed = (growth - 1) * 100
    gap = abs(computed - st.reported_twr)
    print(
        f"    S2 TWR: {gap:.4f} puntos de diferencia: "
        f"{'CORRECTO' if gap <= MAX_TWR_GAP else 'NO COINCIDE'}"
    )
    if gap > MAX_TWR_GAP:
        as_fraction = abs(computed - st.reported_twr * 100)
        print(f"       si viniera en tanto por uno: {as_fraction:.4f} puntos")


def check_transfers(statement: ElementTree.Element) -> None:
    """Whether the sign of each transfer follows its direction (S5)."""
    rows = list(statement.iter("Transfer"))
    agree = sum(
        (row.get("positionAmountInBase", "").startswith("-"))
        == (row.get("direction") == "OUT")
        for row in rows
    )
    cash = sum(row.get("cashTransfer", "") not in ("", "0", "0.00") for row in rows)
    print(f"    S5 traspasos cuyo signo acompaña al sentido: {agree}/{len(rows)}")
    print(f"       traspasos con efectivo: {cash}")


def check_rates(st: ParsedStatement) -> None:
    """Whether every currency in use has a rate for every day (S6)."""
    used = {
        row.currency
        for rows in (st.positions, st.trades, st.cash_movements)
        for row in rows
    } - {st.account.base_currency}
    nav_days = {n.report_date for n in st.navs if n.report_date >= st.from_date}
    complete = 0
    for currency in used:
        days = {r.rate_date for r in st.fx_rates if r.currency == currency}
        complete += nav_days <= days
    print(f"    S6 divisas en uso con cambio todos los días: {complete}/{len(used)}")


async def check_window(
    fetch: Fetch, token: str, query_id: str, start: date, end: date
) -> bool:
    print(f"\nDel {start} al {end}")
    try:
        content = await fetch(token, query_id, start, end)
        # Only source is IBKR, over TLS.
        root = ElementTree.fromstring(content)  # noqa: S314
        describe_xml(root)
        statements = parse_statement(content)
    except FlexError as exc:
        print(f"  Error {exc.code}: {exc.user_message}")
        return False
    for number, (st, raw) in enumerate(
        zip(statements, root.iter("FlexStatement"), strict=True), start=1
    ):
        print(f"  Comprobaciones de la cuenta {number}:")
        days = [n.report_date for n in st.navs]
        if not days:
            print("    Sin valores diarios")
            continue
        print(f"    S1/S7 valores diarios: {len(days)}, {min(days)} a {max(days)}")
        print(f"    Secciones que faltan: {', '.join(st.empty_sections) or 'ninguna'}")
        change = raw.find("ChangeInNAV")
        starting = change.get("startingValue", "") if change is not None else ""
        check_return(st, Decimal(starting.replace(",", "") or 0))
        check_transfers(raw)
        check_rates(st)
    return True


async def main(fetch: Fetch, token: str, query_id: str, today: date) -> None:
    end = last_business_day(today)
    start = end - timedelta(days=WINDOW_DAYS - 1)
    if await check_window(fetch, token, query_id, start, end):
        older_end = start - timedelta(days=1)
        older_start = older_end - timedelta(days=WINDOW_DAYS - 1)
        await check_window(fetch, token, query_id, older_start, older_end)


async def _run() -> None:
    token = getpass.getpass("Token (no se verá al escribir): ").strip()
    query_id = getpass.getpass("ID de consulta (no se verá al escribir): ").strip()
    print("Pidiendo el extracto. Puede tardar varios minutos.")
    client = FlexClient()
    try:
        await main(client.fetch_statement, token, query_id, date.today())
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(_run())
