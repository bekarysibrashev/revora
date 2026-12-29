from datetime import date, timedelta, datetime, UTC
from decimal import Decimal
from uuid import uuid4
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.finance.ledger import CODES, read_ledger, reconcile
from app.modules.finance.schemas import MoneyStatement
from app.modules.reports.service import REPORT_METRIC_CODES

START, END = date(2026, 12, 21), date(2026, 12, 27)
STAMP = datetime(2026, 12, 28, tzinfo=UTC)


def snapshot(first=START, last=END, values=("1000.30", "2000", "1555.61", "1444.69")):
    report = uuid4()
    return [(first, last, report, STAMP, c, v, "KZT") for c, v in zip(CODES, values)]


def test_control_totals_and_no_duplicate_daily_sum():
    assert set(CODES) <= REPORT_METRIC_CODES["cash_receipts"]
    rows = snapshot() + snapshot(START, START, ("0", "1", "1", "0"))
    result, stamp = reconcile(rows, START, END)
    assert result["ledger_inflow"] - result["ledger_outflow"] == Decimal("444.39")
    assert stamp == STAMP


def test_daily_chain_requires_every_day_and_consistent_balances():
    rows = []
    for offset in range(7):
        day = START + timedelta(days=offset)
        rows.extend(snapshot(day, day, (offset, 1, 0, offset+1)))
    assert reconcile(rows[::-1], START, END)[0]["ledger_closing"] == 7
    for bad in [rows[4:], rows[:-1], rows + rows[:1], rows + snapshot(END, END),
                snapshot()[:-1], snapshot(values=(0, 10, 5, 4)), [],
                snapshot(START, START, (1, 1, 0, 2)) + rows[4:]]:
        assert reconcile(bad, START, END) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("branch", [None, uuid4()])
async def test_ledger_scoped_query(branch):
    tenant = uuid4()
    session = AsyncMock()
    main, detail = Mock(), Mock()
    main.all.return_value = snapshot()
    detail.all.return_value = []
    session.execute.side_effect = [main, detail]
    result = MoneyStatement(**await read_ledger(session, tenant, START, END, branch))
    assert result.outflow == Decimal("1555.61")
    sql = session.execute.call_args_list[0].args[0].compile(dialect=postgresql.dialect())
    assert list(sql.params.values()).count(tenant) == 2
    assert "is_active IS true" in str(sql)
    if branch:
        assert session.execute.await_count == 1
        assert branch in sql.params.values()
    else:
        assert "branch_id IS NULL" in str(sql)

def test_units_reconcile_negative_balance_and_reject_partial_detail():
    from app.modules.finance.ledger import reconcile_units
    totals = reconcile(snapshot(), START, END)[0]
    rows = [r + ("a", "Clinic", "branch") for r in snapshot(values=("1010.30", "2000", "1555.61", "1454.69"))]
    extra = [r + ("b", "Additional", "ledger_unit") for r in snapshot(values=(-10, 0, 0, -10))]
    assert reconcile_units(rows, START, END, totals) is None
    assert reconcile_units(rows + extra[:-1], START, END, totals) is None
    units = reconcile_units(rows + extra, START, END, totals)
    assert units[1]["closing"] == -10 and not units[1]["mapped"]
