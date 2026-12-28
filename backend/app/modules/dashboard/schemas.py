from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel

from app.modules.doctors.schemas import DoctorPerformance
from app.modules.contacts.schemas import NewContactSummary
from app.modules.finance.schemas import FinanceSummaryResponse
from app.modules.marketing.schemas import MarketingOverviewResponse
from app.modules.sales.schemas import SalesOverviewResponse


class DashboardCeoResponse(BaseModel):
    finance: FinanceSummaryResponse
    sales: SalesOverviewResponse
    top_doctors: list[DoctorPerformance]
    marketing: MarketingOverviewResponse
    new_contacts: NewContactSummary
    cac: Decimal | None = None
    cost_of_first_patient: Decimal | None = None
    date_from: date
    date_to: date
    branch_id: UUID | None
    data_as_of: datetime | None


class DashboardDailyPoint(BaseModel):
    day: date
    revenue_accrual: Decimal
    revenue_payment: Decimal
    expenses: Decimal
    appointments: int
    completed: int
    cancelled: int
    no_show: int
    transferred: int


class DashboardWeekdayPoint(BaseModel):
    weekday: str
    appointments: int
    completed: int
    cancelled: int
    no_show: int
    completion_rate: Decimal
    no_show_rate: Decimal


class DashboardForecastPoint(BaseModel):
    day: date
    forecast: Decimal
    lower: Decimal
    upper: Decimal


class DashboardForecast(BaseModel):
    available: bool
    reason: str | None = None
    method: str = "linear_trend_7d"
    training_days: int
    r_squared: Decimal | None = None
    points: list[DashboardForecastPoint]


class DashboardAnalyticsLayersResponse(BaseModel):
    daily: list[DashboardDailyPoint]
    weekdays: list[DashboardWeekdayPoint]
    forecast: DashboardForecast
    date_from: date
    date_to: date
    branch_id: UUID | None
    data_as_of: datetime | None
    available_metrics: list[str]
    source_note: str


class InsightResponse(BaseModel):
    id: UUID
    branch_id: UUID | None
    insight_type: str
    severity: str
    title: str
    description: str
    evidence: dict[str, object]
    detected_at: datetime
    valid_until: datetime | None


class InsightListResponse(BaseModel):
    items: list[InsightResponse]
    total: int


class InsightDismissResponse(BaseModel):
    message: str = "Insight dismissed"
