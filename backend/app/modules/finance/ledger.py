"""Use all four fields from one statement or a continuous series of daily statements."""
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import and_, or_, select

from app.modules.reports.models import OfficialReportImport as Report, OfficialReportMetric as Metric

CODES = ("ledger_opening", "ledger_inflow", "ledger_outflow", "ledger_closing")


def reconcile(rows, start: date, end: date, *, sources=None):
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
            rid, stamp, fields = groups[key]
            if sources is not None:
                sources.add(rid)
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
    sources = set()
    result = reconcile(rows, start, end, sources=sources)
    if result is None:
        return None
    values, stamp = result
    statement = {**amounts(values), "data_as_of": stamp}
    if branch_id is None:
        # Only the exact reports used above, never a mixture of daily and weekly rows.
        detail = (await session.execute(
            select(Report.period_from, Report.period_to, Report.id, Report.created_at,
                   Metric.metric_code, Metric.value, Metric.unit, Metric.dimension_key,
                   Metric.dimension_label, Metric.dimension_type)
            .join(Metric, Metric.report_id == Report.id)
            .where(Report.tenant_id == tenant_id, Metric.tenant_id == tenant_id,
                   Report.is_active.is_(True), Report.id.in_(sources),
                   Metric.dimension_type.in_(("branch", "ledger_unit")),
                   Metric.metric_code.in_(CODES))
        )).all()
        statement["units"] = reconcile_units(detail, start, end, values)
    return statement


def amounts(values):
    return {k.removeprefix("ledger_"): v for k, v in values.items()}


def reconcile_units(rows, start, end, totals):
    groups = {}
    for row in rows:
        key, label, kind = row[7:]
        groups.setdefault((key, label, kind), []).append(row[:7])
    if not groups:
        return None
    units = []
    for (_, label, kind), series in groups.items():
        result = reconcile(series, start, end)
        if result is None:
            return None
        units.append(dict(label=label, mapped=kind == "branch", **amounts(result[0])))
    if any(sum(u[k] for u in units) != v for k, v in amounts(totals).items()):
        return None
    return sorted(units, key=lambda u: (not u["mapped"], u["label"]))
