from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class MarketingSourcePerformance(BaseModel):
    source: str
    spend_currency: str | None = None
    revenue_currency: str | None = None
    spend: Decimal
    attributed_revenue: Decimal
    roas: Decimal | None


class MarketingOverviewResponse(BaseModel):
    total_spend: Decimal
    total_attributed_revenue: Decimal
    roas: Decimal | None
    romi: Decimal | None = None
    currency: str | None = None
    sources: list[MarketingSourcePerformance]
    date_from: date
    date_to: date
    branch_id: UUID | None
    data_as_of: datetime | None


class MetaCampaignFunnel(BaseModel):
    account_external_id: str
    campaign_external_id: str
    campaign_name: str
    sample_lead_ids: list[UUID]
    spend: Decimal
    spend_currency: str
    meta_leads: int
    matched_leads: int
    booked_leads: int
    visited_leads: int
    paid_leads: int
    linked_patient_payment: Decimal | None
    revenue_currency: str | None
    cpl: Decimal | None
    cost_per_booking: Decimal | None
    cac: Decimal | None
    lead_to_booking: Decimal | None
    booking_to_visit: Decimal | None
    visit_to_payment: Decimal | None
    romi: Decimal | None
    campaign_effect_status: str = "unknown_without_experiment"
    data_gap: str | None


class MetaFunnelResponse(BaseModel):
    date_from: date
    date_to: date
    campaigns: list[MetaCampaignFunnel]
    definition: str = (
        "Лиды созданы в периоде; записи, визиты и оплаты произошли в периоде "
        "после лида. Доход учитывается только после подтверждённого визита "
        "и оплаты 1С. ROMI рассчитан по выручке, без себестоимости лечения."
    )
    id_contract: str = (
        "campaign_external_id = Meta campaign_id; sample_lead_ids = leads.id. "
        "Задачи продаж имеют отдельный task.id."
    )


class MetaAdsAccountResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    external_account_id: str
    name: str
    account_status: int
    currency: str
    timezone_name: str
    last_sync_attempted_at: datetime | None
    last_synced_at: datetime | None
    last_error: str | None


class MetaAdsStatusResponse(BaseModel):
    configured: bool
    requested_account_ids: list[str]
    accounts: list[MetaAdsAccountResponse]
    attribution_windows: list[str]
    action_report_time: str
    auto_sync_enabled: bool
    last_sync_attempted_at: datetime | None
    last_synced_at: datetime | None


class MetaAdsSyncResponse(BaseModel):
    status: str
    accounts_synced: int
    rows_received: int
    rows_written: int
    date_from: date
    date_to: date
    synced_at: datetime


class MetaReconciliationMetrics(BaseModel):
    spend: Decimal
    impressions: int
    clicks: int
    leads: int
    conversations_started: int


class MetaAccountReconciliation(BaseModel):
    account_external_id: str
    local: MetaReconciliationMetrics
    live: MetaReconciliationMetrics
    difference: MetaReconciliationMetrics
    matches: bool


class MetaAdsReconciliationResponse(BaseModel):
    status: str
    matches: bool
    accounts: list[MetaAccountReconciliation]
    attribution_windows: list[str]
    action_report_time: str
    date_from: date
    date_to: date
    checked_at: datetime


class MetaCampaignPerformance(BaseModel):
    account_external_id: str
    account_name: str
    currency: str
    campaign_external_id: str
    campaign_name: str
    status: str
    effective_status: str
    spend: Decimal
    impressions: int
    clicks: int
    unique_clicks: int
    link_clicks: int
    outbound_clicks: int
    landing_page_views: int
    leads: int
    purchases: int
    conversations_started: int
    messaging_connections: int
    video_plays: int
    video_thruplays: int
    ctr: Decimal | None
    cpc: Decimal | None
    cpm: Decimal | None
    cost_per_lead: Decimal | None
    cost_per_conversation: Decimal | None
    click_to_conversation_rate: Decimal | None
    landing_page_view_rate: Decimal | None
    video_thruplay_rate: Decimal | None
    attributed_revenue: Decimal
    attributed_revenue_currency: str | None
    attributed_leads: int
    roas: Decimal | None
    romi: Decimal | None
    attribution_confidence: Decimal | None


class MetaAccountPerformance(BaseModel):
    account_external_id: str
    account_name: str
    currency: str
    spend: Decimal
    impressions: int
    clicks: int
    conversations_started: int
    leads: int
    ctr: Decimal | None
    cpc: Decimal | None
    cost_per_conversation: Decimal | None


class MetaPeriodComparison(BaseModel):
    previous_date_from: date
    previous_date_to: date
    total_spend: Decimal
    conversations_started: int
    leads: int
    cost_per_conversation: Decimal | None
    spend_change: Decimal | None
    conversations_change: Decimal | None
    leads_change: Decimal | None
    cost_per_conversation_change: Decimal | None


class MetaCampaignAlert(BaseModel):
    severity: str
    code: str
    account_external_id: str
    campaign_external_id: str
    campaign_name: str
    title: str
    description: str


class MetaBudgetRecommendation(BaseModel):
    rank: int
    action: str
    account_external_id: str
    campaign_external_id: str
    campaign_name: str
    score: int
    result_metric: str
    results: int
    cost_per_result: Decimal | None
    suggested_budget_change_percent: int
    reason: str


class MetaAdsOverviewResponse(BaseModel):
    total_spend: Decimal
    currency: str | None
    impressions: int
    clicks: int
    unique_clicks: int
    link_clicks: int
    outbound_clicks: int
    landing_page_views: int
    leads: int
    purchases: int
    conversations_started: int
    messaging_connections: int
    video_plays: int
    video_thruplays: int
    ctr: Decimal | None
    cpc: Decimal | None
    cpm: Decimal | None
    cost_per_lead: Decimal | None
    cost_per_conversation: Decimal | None
    click_to_conversation_rate: Decimal | None
    landing_page_view_rate: Decimal | None
    video_thruplay_rate: Decimal | None
    selected_account_id: str | None
    comparison: MetaPeriodComparison
    alerts: list[MetaCampaignAlert]
    recommendations: list[MetaBudgetRecommendation]
    accounts: list[MetaAccountPerformance]
    campaigns: list[MetaCampaignPerformance]
    date_from: date
    date_to: date
    data_as_of: datetime | None
