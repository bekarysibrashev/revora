from datetime import date, timedelta
from decimal import Decimal
from math import sqrt
from uuid import UUID

from app.core.errors import AppError
from app.modules.auth.models import User, UserRole
from app.modules.contacts.service import ContactService
from app.modules.dashboard.repository import DashboardRepository
from app.modules.dashboard.schemas import (
    DashboardAnalyticsLayersResponse,
    DashboardCeoResponse,
    DashboardDailyPoint,
    DashboardForecast,
    DashboardForecastPoint,
    DashboardWeekdayPoint,
)
from app.modules.doctors.service import DoctorsService
from app.modules.finance.service import FinanceService
from app.modules.marketing.service import MarketingService
from app.modules.sales.service import SalesService


class DashboardService:
    def __init__(
        self,
        finance: FinanceService,
        sales: SalesService,
        doctors: DoctorsService,
        marketing: MarketingService,
        contacts: ContactService,
        repository: DashboardRepository | None = None,
    ) -> None:
        self.repository = repository
        self.finance = finance
        self.sales = sales
        self.doctors = doctors
        self.marketing = marketing
        self.contacts = contacts

    async def analytics_layers(
        self, user: User, date_from: date, date_to: date, branch_id: UUID | None
    ) -> DashboardAnalyticsLayersResponse:
        if user.role not in {UserRole.OWNER, UserRole.MANAGER}:
            raise AppError("FORBIDDEN", "CEO dashboard is not available for this role", 403)
        if date_from > date_to:
            raise AppError("INVALID_DATE_RANGE", "date_from must not be after date_to", 422)
        if (date_to - date_from).days > 366:
            raise AppError("DATE_RANGE_TOO_LARGE", "Analytics range cannot exceed 367 days", 422)
        if self.repository is None:
            raise AppError("ANALYTICS_NOT_CONFIGURED", "Dashboard analytics repository is not configured", 503)
        branch_ids = self._branch_scope(user, branch_id)
        timeline = await self.repository.timeline(user.tenant_id, date_from, date_to, branch_ids)
        by_day = {item.day: item for item in timeline.items}
        daily: list[DashboardDailyPoint] = []
        cursor = date_from
        while cursor <= date_to:
            item = by_day.get(cursor)
            daily.append(
                DashboardDailyPoint(
                    day=cursor,
                    revenue_accrual=item.revenue_accrual if item else Decimal("0"),
                    revenue_payment=item.revenue_payment if item else Decimal("0"),
                    expenses=item.expenses if item else Decimal("0"),
                    appointments=item.appointments if item else 0,
                    completed=item.completed if item else 0,
                    cancelled=item.cancelled if item else 0,
                    no_show=item.no_show if item else 0,
                    transferred=item.transferred if item else 0,
                )
            )
            cursor += timedelta(days=1)
        return DashboardAnalyticsLayersResponse(
            daily=daily,
            weekdays=self._weekdays(daily),
            forecast=self._forecast(daily, date_to),
            date_from=date_from,
            date_to=date_to,
            branch_id=branch_id,
            data_as_of=timeline.data_as_of,
            available_metrics=sorted(timeline.available_metrics),
            source_note=(
                "Активные ежедневные отчёты 1С с резервом из построчной детализации; "
                "прогноз и сценарии не являются бухгалтерским фактом"
            ),
        )

    @staticmethod
    def _branch_scope(user: User, branch_id: UUID | None) -> list[UUID] | None:
        allowed = [link.branch_id for link in user.branch_links]
        if branch_id:
            if allowed and branch_id not in allowed:
                raise AppError("BRANCH_FORBIDDEN", "Branch is outside your access scope", 403)
            return [branch_id]
        return allowed if user.role == UserRole.ADMINISTRATOR else None

    @staticmethod
    def _weekdays(daily: list[DashboardDailyPoint]) -> list[DashboardWeekdayPoint]:
        labels = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
        buckets = [
            {"appointments": 0, "completed": 0, "cancelled": 0, "no_show": 0}
            for _ in labels
        ]
        for item in daily:
            bucket = buckets[item.day.weekday()]
            for key in bucket:
                bucket[key] += getattr(item, key)
        return [
            DashboardWeekdayPoint(
                weekday=labels[index],
                **bucket,
                completion_rate=(
                    Decimal(bucket["completed"]) / Decimal(bucket["appointments"])
                    if bucket["appointments"]
                    else Decimal("0")
                ),
                no_show_rate=(
                    Decimal(bucket["no_show"]) / Decimal(bucket["appointments"])
                    if bucket["appointments"]
                    else Decimal("0")
                ),
            )
            for index, bucket in enumerate(buckets)
        ]

    @staticmethod
    def _forecast(daily: list[DashboardDailyPoint], date_to: date) -> DashboardForecast:
        values = [float(item.revenue_accrual) for item in daily]
        if len(values) < 7 or sum(values) <= 0:
            return DashboardForecast(
                available=False,
                reason="Для прогноза нужно минимум 7 дней с фактической выручкой",
                training_days=len(values),
                points=[],
            )
        n = len(values)
        x_mean = (n - 1) / 2
        y_mean = sum(values) / n
        denominator = sum((x - x_mean) ** 2 for x in range(n))
        slope = sum(
            (x - x_mean) * (y - y_mean) for x, y in enumerate(values)
        ) / denominator
        intercept = y_mean - slope * x_mean
        fitted = [intercept + slope * x for x in range(n)]
        residuals = [
            actual - predicted for actual, predicted in zip(values, fitted, strict=True)
        ]
        residual_sum = sum(value * value for value in residuals)
        rmse = sqrt(residual_sum / n)
        total_variance = sum((value - y_mean) ** 2 for value in values)
        r_squared = 1 - (residual_sum / total_variance) if total_variance else 0
        points = []
        for offset in range(1, 8):
            estimate = max(0.0, intercept + slope * (n - 1 + offset))
            uncertainty = 1.96 * rmse * sqrt(1 + offset / n)
            points.append(
                DashboardForecastPoint(
                    day=date_to + timedelta(days=offset),
                    forecast=Decimal(str(round(estimate, 2))),
                    lower=Decimal(str(round(max(0.0, estimate - uncertainty), 2))),
                    upper=Decimal(str(round(estimate + uncertainty, 2))),
                )
            )
        return DashboardForecast(
            available=True,
            training_days=n,
            r_squared=Decimal(str(round(max(0.0, min(1.0, r_squared)), 4))),
            points=points,
        )

    async def ceo(
        self, user: User, date_from: date, date_to: date, branch_id: UUID | None
    ) -> DashboardCeoResponse:
        if user.role not in {UserRole.OWNER, UserRole.MANAGER}:
            raise AppError("FORBIDDEN", "CEO dashboard is not available for this role", 403)
        finance = await self.finance.summary(user, date_from, date_to, branch_id)
        sales = await self.sales.overview(user, date_from, date_to, branch_id)
        doctors = await self.doctors.overview(user, date_from, date_to, branch_id)
        marketing = await self.marketing.overview(user, date_from, date_to, branch_id)
        new_contacts = (await self.contacts.new_contacts(user, date_from, date_to, limit=1)).summary
        timestamps = [
            item
            for item in (
                finance.meta.data_as_of,
                sales.meta.data_as_of,
                doctors.data_as_of,
                marketing.data_as_of,
            )
            if item
        ]
        # Task 2: CAC ("Стоимость первичного пациента" is the same figure
        # under its other common label in dental-clinic reporting, not a
        # second formula) -- needs marketing spend and a 1C-confirmed
        # primary-patient count together, so it is computed here rather
        # than inside either module alone. None (never a fabricated 0)
        # when there were no confirmed primary patients to divide by.
        cac = (
            marketing.total_spend / Decimal(sales.patients_primary)
            if sales.patients_primary
            else None
        )
        return DashboardCeoResponse(
            finance=finance,
            sales=sales,
            top_doctors=doctors.items[:5],
            marketing=marketing,
            new_contacts=new_contacts,
            cac=cac,
            cost_of_first_patient=cac,
            date_from=date_from,
            date_to=date_to,
            branch_id=branch_id,
            data_as_of=max(timestamps) if timestamps else None,
        )
