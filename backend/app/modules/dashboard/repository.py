"""Read models used by the four CEO analytics layers."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Date as SqlDate
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.finance.models import ExpenseFact, PayrollFact, RevenueFact
from app.modules.reports.models import OfficialReportImport, OfficialReportMetric
from app.modules.reports.repository import REPORT_TYPE_BY_METRIC
from app.modules.sales.models import Appointment
from app.shared.timezone import clinic_day_end_exclusive, clinic_day_start


@dataclass(slots=True)
class DailyAnalyticsFact:
    day: date
    revenue_accrual: Decimal = Decimal("0")
    revenue_payment: Decimal = Decimal("0")
    expenses: Decimal = Decimal("0")
    appointments: int = 0
    completed: int = 0
    cancelled: int = 0
    no_show: int = 0
    transferred: int = 0


@dataclass(slots=True)
class AnalyticsTimeline:
    items: list[DailyAnalyticsFact]
    data_as_of: datetime | None
    available_metrics: set[str]


class DashboardRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def timeline(
        self,
        tenant_id: UUID,
        date_from: date,
        date_to: date,
        branch_ids: list[UUID] | None,
    ) -> AnalyticsTimeline:
        rows: dict[date, DailyAnalyticsFact] = {}
        timestamps: list[datetime] = []
        available_metrics: set[str] = set()
        revenue_day = func.timezone("Asia/Almaty", RevenueFact.occurred_at).cast(SqlDate)
        appointment_day = func.timezone("Asia/Almaty", Appointment.starts_at).cast(SqlDate)
        start = clinic_day_start(date_from)
        end = clinic_day_end_exclusive(date_to)

        revenue_stmt = (
            select(
                revenue_day.label("day"),
                func.coalesce(func.sum(case((RevenueFact.recognition_type == "accrual", RevenueFact.amount), else_=0)), 0),
                func.coalesce(func.sum(case((RevenueFact.recognition_type == "payment", RevenueFact.amount), else_=0)), 0),
                func.max(RevenueFact.updated_at),
            )
            .where(
                RevenueFact.tenant_id == tenant_id,
                RevenueFact.occurred_at >= start,
                RevenueFact.occurred_at < end,
            )
            .group_by(revenue_day)
            .order_by(revenue_day)
        )
        if branch_ids is not None:
            revenue_stmt = revenue_stmt.where(RevenueFact.branch_id.in_(branch_ids))
        for day, accrual, payment, updated_at in (await self.session.execute(revenue_stmt)).all():
            available_metrics.update({"revenue_accrual", "revenue_payment"})
            item = rows.setdefault(day, DailyAnalyticsFact(day=day))
            item.revenue_accrual = Decimal(accrual or 0)
            item.revenue_payment = Decimal(payment or 0)
            if updated_at:
                timestamps.append(updated_at)

        expense_stmt = (
            select(ExpenseFact.occurred_on, func.coalesce(func.sum(ExpenseFact.amount), 0), func.max(ExpenseFact.updated_at))
            .where(
                ExpenseFact.tenant_id == tenant_id,
                ExpenseFact.occurred_on >= date_from,
                ExpenseFact.occurred_on <= date_to,
            )
            .group_by(ExpenseFact.occurred_on)
        )
        if branch_ids is not None:
            expense_stmt = expense_stmt.where(ExpenseFact.branch_id.in_(branch_ids))
        for day, amount, updated_at in (await self.session.execute(expense_stmt)).all():
            available_metrics.add("operating_expenses")
            rows.setdefault(day, DailyAnalyticsFact(day=day)).expenses += Decimal(amount or 0)
            if updated_at:
                timestamps.append(updated_at)

        payroll_stmt = (
            select(PayrollFact.occurred_on, func.coalesce(func.sum(PayrollFact.amount), 0), func.max(PayrollFact.updated_at))
            .where(
                PayrollFact.tenant_id == tenant_id,
                PayrollFact.occurred_on >= date_from,
                PayrollFact.occurred_on <= date_to,
            )
            .group_by(PayrollFact.occurred_on)
        )
        if branch_ids is not None:
            payroll_stmt = payroll_stmt.where(PayrollFact.branch_id.in_(branch_ids))
        for day, amount, updated_at in (await self.session.execute(payroll_stmt)).all():
            available_metrics.add("payroll_accrual")
            rows.setdefault(day, DailyAnalyticsFact(day=day)).expenses += Decimal(amount or 0)
            if updated_at:
                timestamps.append(updated_at)

        appointment_stmt = (
            select(
                appointment_day.label("day"),
                func.count(Appointment.id),
                func.sum(case((Appointment.has_reception.is_(True), 1), else_=0)),
                func.sum(case((Appointment.status == "cancelled", 1), else_=0)),
                func.sum(case((Appointment.status == "no_show", 1), else_=0)),
                func.sum(case((Appointment.status == "transferred", 1), else_=0)),
                func.max(Appointment.updated_at),
            )
            .where(
                Appointment.tenant_id == tenant_id,
                Appointment.starts_at >= start,
                Appointment.starts_at < end,
            )
            .group_by(appointment_day)
            .order_by(appointment_day)
        )
        if branch_ids is not None:
            appointment_stmt = appointment_stmt.where(Appointment.branch_id.in_(branch_ids))
        for day, total, completed, cancelled, no_show, transferred, updated_at in (
            await self.session.execute(appointment_stmt)
        ).all():
            available_metrics.update(
                {
                    "appointments_total",
                    "appointments_completed",
                    "appointments_cancelled",
                    "appointments_no_show",
                    "appointments_transferred",
                }
            )
            item = rows.setdefault(day, DailyAnalyticsFact(day=day))
            item.appointments = int(total or 0)
            item.completed = int(completed or 0)
            item.cancelled = int(cancelled or 0)
            item.no_show = int(no_show or 0)
            item.transferred = int(transferred or 0)
            if updated_at:
                timestamps.append(updated_at)

        # Production 1C sends verified daily snapshots. They are
        # authoritative and replace, rather than add to, legacy detail for
        # the same day and metric.
        metric_codes = {
            "revenue_accrual",
            "revenue_payment",
            "operating_expenses",
            "appointments_total",
            "appointments_completed",
            "appointments_cancelled",
            "appointments_no_show",
            "appointments_transferred",
        }
        report_pairs = [
            and_(
                OfficialReportMetric.metric_code == code,
                OfficialReportImport.report_type == REPORT_TYPE_BY_METRIC[code],
            )
            for code in metric_codes
        ]
        official_stmt = (
            select(
                OfficialReportImport.period_from,
                OfficialReportMetric.metric_code,
                func.sum(OfficialReportMetric.value),
                func.max(OfficialReportMetric.updated_at),
            )
            .join(
                OfficialReportImport,
                OfficialReportImport.id == OfficialReportMetric.report_id,
            )
            .where(
                OfficialReportImport.tenant_id == tenant_id,
                OfficialReportMetric.tenant_id == tenant_id,
                OfficialReportImport.is_active.is_(True),
                OfficialReportImport.period_from == OfficialReportImport.period_to,
                OfficialReportImport.period_from >= date_from,
                OfficialReportImport.period_to <= date_to,
                or_(*report_pairs),
            )
            .group_by(
                OfficialReportImport.period_from,
                OfficialReportMetric.metric_code,
            )
        )
        if branch_ids is None:
            official_stmt = official_stmt.where(
                OfficialReportMetric.dimension_type == "clinic",
                OfficialReportMetric.branch_id.is_(None),
            )
        else:
            official_stmt = official_stmt.where(
                OfficialReportMetric.dimension_type == "branch",
                OfficialReportMetric.branch_id.in_(branch_ids),
            )
        field_by_metric = {
            "revenue_accrual": "revenue_accrual",
            "revenue_payment": "revenue_payment",
            "operating_expenses": "expenses",
            "appointments_total": "appointments",
            "appointments_completed": "completed",
            "appointments_cancelled": "cancelled",
            "appointments_no_show": "no_show",
            "appointments_transferred": "transferred",
        }
        count_metrics = {
            "appointments_total",
            "appointments_completed",
            "appointments_cancelled",
            "appointments_no_show",
            "appointments_transferred",
        }
        for day, metric_code, value, updated_at in (
            await self.session.execute(official_stmt)
        ).all():
            available_metrics.add(metric_code)
            item = rows.setdefault(day, DailyAnalyticsFact(day=day))
            normalized_value = (
                int(value or 0)
                if metric_code in count_metrics
                else Decimal(value or 0)
            )
            setattr(item, field_by_metric[metric_code], normalized_value)
            if updated_at:
                timestamps.append(updated_at)

        return AnalyticsTimeline(
            items=[rows[key] for key in sorted(rows)],
            data_as_of=max(timestamps) if timestamps else None,
            available_metrics=available_metrics,
        )
