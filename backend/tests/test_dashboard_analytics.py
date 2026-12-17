from datetime import date, timedelta
from decimal import Decimal

from app.modules.dashboard.schemas import DashboardDailyPoint
from app.modules.dashboard.service import DashboardService


def daily_point(day: date, revenue: str, *, appointments: int = 0, completed: int = 0, no_show: int = 0) -> DashboardDailyPoint:
    return DashboardDailyPoint(
        day=day,
        revenue_accrual=Decimal(revenue),
        revenue_payment=Decimal("0"),
        expenses=Decimal("0"),
        appointments=appointments,
        completed=completed,
        cancelled=0,
        no_show=no_show,
        transferred=0,
    )


def test_forecast_follows_a_linear_revenue_trend() -> None:
    start = date(2026, 12, 1)
    daily = [daily_point(start + timedelta(days=index), str(100 + index * 10)) for index in range(10)]

    forecast = DashboardService._forecast(daily, daily[-1].day)

    assert forecast.available is True
    assert forecast.r_squared == Decimal("1.0")
    assert forecast.points[0].forecast == Decimal("200.0")
    assert forecast.points[-1].forecast == Decimal("260.0")


def test_forecast_stays_unavailable_without_enough_history() -> None:
    start = date(2026, 12, 1)
    daily = [daily_point(start + timedelta(days=index), "100") for index in range(6)]

    forecast = DashboardService._forecast(daily, daily[-1].day)

    assert forecast.available is False
    assert forecast.points == []


def test_weekday_diagnostics_aggregate_real_appointment_outcomes() -> None:
    monday = date(2026, 12, 7)
    daily = [
        daily_point(monday, "0", appointments=10, completed=7, no_show=2),
        daily_point(monday + timedelta(days=7), "0", appointments=5, completed=4, no_show=1),
    ]

    monday_bucket = DashboardService._weekdays(daily)[0]

    assert monday_bucket.appointments == 15
    assert monday_bucket.completed == 11
    assert monday_bucket.no_show == 3
    assert monday_bucket.no_show_rate == Decimal("0.2")
