"""Use all four fields from one statement or a continuous series of daily statements."""
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import and_, or_, select

from app.modules.reports.models import OfficialReportImport as Report, OfficialReportMetric as Metric

CODES = ("ledger_opening", "ledger_inflow", "ledger_outflow", "ledger_closing")


def reconcile(rows, start: date, end: date):
    groups = {}
    for first, last, rid, timestamp, code, value, unit in rows:
        key = (first, last)
        source, _, fields = groups.setdefault(key, (rid, timestamp, {}))
        if source != rid or code in fields or unit != "KZT" or value is None:
            return None
        fields[code] = Decimal(value)

    def combine(keys):
        opening = closing = None
        incoming = outgoing = Decimal(0)
        times = []
        for key in keys:
            if key not in groups:
                return None
            _, stamp, fields = groups[key]
            if fields.keys() != set(CODES):
                return None
            before, plus, minus, after = (fields[c] for c in CODES)
            if before + plus - minus != after or (closing is not None and before != closing):
                return None
            if opening is None:
                opening = before
            closing = after
            incoming += plus
            outgoing += minus
            times.append(stamp)
        return dict(zip(CODES, (opening, incoming, outgoing, closing))), max(times)

    days = (end - start).days + 1
    if days < 1:
        return None
    if days == 1:
        return combine([(start, end)])
    daily = [start + timedelta(days=i) for i in range(days)]
    exact = groups.get((start, end))
    if exact and all(t <= exact[1] for _, t, _ in groups.values()):
        return combine([(start, end)])
    return combine((d, d) for d in daily)


async def read_ledger(session, tenant_id, start, end, branch_id):
    scope = (and_(Metric.dimension_type == "clinic", Metric.branch_id.is_(None))
             if branch_id is None else
             and_(Metric.dimension_type == "branch", Metric.branch_id == branch_id))
    rows = (await session.execute(
        select(Report.period_from, Report.period_to, Report.id, Report.created_at,
               Metric.metric_code, Metric.value, Metric.unit)
        .join(Metric, Metric.report_id == Report.id)
        .where(Report.tenant_id == tenant_id, Metric.tenant_id == tenant_id,
               Report.is_active.is_(True), Report.report_type == "cash_receipts",
               Report.period_from >= start, Report.period_to <= end,
               or_(Report.period_from == Report.period_to,
                   and_(Report.period_from == start, Report.period_to == end)),
               scope, Metric.metric_code.in_(CODES))
    )).all()
    result = reconcile(rows, start, end)
    if result is None:
        return None
    values, stamp = result
    return {**{k.removeprefix("ledger_"): v for k, v in values.items()}, "data_as_of": stamp}
