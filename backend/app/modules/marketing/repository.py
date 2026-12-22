from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.finance.models import RevenueFact
from app.modules.marketing.meta_client import MetaAccountData, MetaCampaignDay
from app.modules.marketing.models import (
    AttributionFact,
    MarketingSpendFact,
    MetaAdsAccount,
    MetaCampaignDailyMetric,
)
from app.modules.sales.models import Appointment, Lead


@dataclass(frozen=True)
class MarketingTotals:
    spend_by_source: dict[str, Decimal]
    revenue_by_source: dict[str, Decimal]
    data_as_of: datetime | None
    spend_currency_by_source: dict[str, str | None]
    revenue_currency_by_source: dict[str, str | None]


@dataclass(frozen=True)
class CampaignJourney:
    leads: list[tuple]
    appointments: list[tuple]
    payments: list[tuple]


@dataclass(frozen=True)
class MetaCampaignTotals:
    account_external_id: str
    account_name: str
    currency: str
    campaign_external_id: str
    campaign_name: str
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
    status: str = "UNKNOWN"
    effective_status: str = "UNKNOWN"


class MarketingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    @staticmethod
    def _confirmed_visit():
        return (
            select(Appointment.id)
            .where(
                Appointment.tenant_id == AttributionFact.tenant_id,
                Appointment.patient_id == RevenueFact.patient_id,
                Appointment.has_reception.is_(True),
                Appointment.starts_at >= Lead.created_at,
                Appointment.starts_at <= RevenueFact.occurred_at,
            )
            .correlate(AttributionFact, Lead, RevenueFact)
            .exists()
        )

    async def commit(self) -> None:
        await self.session.commit()

    async def unresolved_meta_ad_ids(self, tenant_id: UUID) -> list[str]:
        rows = await self.session.scalars(
            select(Lead.attribution_data["ad_id"].astext)
            .where(
                Lead.tenant_id == tenant_id,
                Lead.source == "meta",
                Lead.attribution_data.has_key("ad_id"),  # noqa: W601
                ~Lead.attribution_data.has_key("campaign_id"),  # noqa: W601
            )
            .distinct()
            .limit(500)
        )
        return [value for value in rows if value]

    async def enrich_meta_ad(self, tenant_id: UUID, data) -> None:
        leads = await self.session.scalars(
            select(Lead).where(
                Lead.tenant_id == tenant_id,
                Lead.source == "meta",
                Lead.attribution_data["ad_id"].astext == data.ad_id,
            )
        )
        for lead in leads:
            lead.attribution_data = {
                **lead.attribution_data,
                "account_id": data.account_id,
                "campaign_id": data.campaign_id,
                "adset_id": data.adset_id,
                "ad_id": data.ad_id,
            }
            facts = await self.session.scalars(
                select(AttributionFact).where(
                    AttributionFact.tenant_id == tenant_id,
                    AttributionFact.lead_id == lead.id,
                )
            )
            for fact in facts:
                fact.attribution_data = dict(lead.attribution_data)

    async def campaign_attribution_totals(
        self, tenant_id: UUID, date_from: date, date_to: date
    ) -> dict[str, tuple[Decimal, int, str | None]]:
        rows = await self.session.execute(
            select(
                AttributionFact.attribution_data["campaign_id"].astext.label("campaign_key"),
                func.sum(AttributionFact.attributed_amount),
                func.count(func.distinct(AttributionFact.lead_id)),
                func.max(AttributionFact.currency),
                func.count(func.distinct(AttributionFact.currency)),
            )
            .join(RevenueFact, RevenueFact.id == AttributionFact.revenue_fact_id)
            .join(Lead, Lead.id == AttributionFact.lead_id)
            .where(
                AttributionFact.tenant_id == tenant_id,
                Lead.tenant_id == tenant_id,
                Lead.patient_id == RevenueFact.patient_id,
                self._confirmed_visit(),
                AttributionFact.source == "meta",
                AttributionFact.attribution_data.has_key("campaign_id"),  # noqa: W601
                RevenueFact.recognition_type == "payment",
                RevenueFact.occurred_at >= self._start(date_from),
                RevenueFact.occurred_at < self._end(date_to),
            )
            .group_by("campaign_key")
        )
        return {
            row[0]: (
                Decimal(row[1] or 0),
                int(row[2] or 0),
                row[3] if int(row[4] or 0) == 1 else None,
            )
            for row in rows
        }

    async def overview(
        self, tenant_id: UUID, date_from: date, date_to: date, branch_id: UUID | None
    ) -> MarketingTotals:
        spend_statement = (
            select(
                MarketingSpendFact.source,
                func.sum(MarketingSpendFact.amount),
                func.max(MarketingSpendFact.updated_at),
                func.max(MarketingSpendFact.currency),
                func.count(func.distinct(MarketingSpendFact.currency)),
            )
            .where(
                MarketingSpendFact.tenant_id == tenant_id,
                MarketingSpendFact.spend_date >= date_from,
                MarketingSpendFact.spend_date <= date_to,
            )
            .group_by(MarketingSpendFact.source)
        )
        if branch_id:
            spend_statement = spend_statement.where(MarketingSpendFact.branch_id == branch_id)
        spend_rows = (await self.session.execute(spend_statement)).all()

        revenue_statement = (
            select(
                AttributionFact.source,
                func.sum(AttributionFact.attributed_amount),
                func.max(AttributionFact.updated_at),
                func.max(AttributionFact.currency),
                func.count(func.distinct(AttributionFact.currency)),
            )
            .join(RevenueFact, RevenueFact.id == AttributionFact.revenue_fact_id)
            .join(Lead, Lead.id == AttributionFact.lead_id)
            .where(
                AttributionFact.tenant_id == tenant_id,
                Lead.tenant_id == tenant_id,
                Lead.patient_id == RevenueFact.patient_id,
                self._confirmed_visit(),
                RevenueFact.recognition_type == "payment",
                RevenueFact.occurred_at >= self._start(date_from),
                RevenueFact.occurred_at < self._end(date_to),
            )
            .group_by(AttributionFact.source)
        )
        if branch_id:
            revenue_statement = revenue_statement.where(RevenueFact.branch_id == branch_id)
        revenue_rows = (await self.session.execute(revenue_statement)).all()
        timestamps = [row[2] for row in [*spend_rows, *revenue_rows] if row[2]]
        return MarketingTotals(
            spend_by_source={row[0]: Decimal(row[1]) for row in spend_rows},
            revenue_by_source={row[0]: Decimal(row[1]) for row in revenue_rows},
            data_as_of=max(timestamps) if timestamps else None,
            spend_currency_by_source={row[0]: row[3] if row[4] == 1 else None for row in spend_rows},
            revenue_currency_by_source={row[0]: row[3] if row[4] == 1 else None for row in revenue_rows},
        )

    async def campaign_journey(
        self, tenant_id: UUID, date_from: date, date_to: date
    ) -> CampaignJourney:
        """Read first-party events; the service assigns each event to one lead."""
        start, end = self._start(date_from), self._end(date_to)
        leads = (await self.session.execute(
            select(Lead.id, Lead.patient_id, Lead.created_at,
                   Lead.attribution_data["campaign_id"].astext)
            .where(Lead.tenant_id == tenant_id, Lead.source == "meta",
                   Lead.created_at >= start, Lead.created_at < end,
                   Lead.attribution_data.has_key("campaign_id"))  # noqa: W601
        )).all()
        patient_ids = {row[1] for row in leads if row[1] is not None}
        if not patient_ids:
            return CampaignJourney(leads, [], [])
        appointments = (await self.session.execute(
            select(Appointment.id, Appointment.patient_id, Appointment.starts_at,
                   Appointment.has_reception, Appointment.status)
            .where(Appointment.tenant_id == tenant_id,
                   Appointment.patient_id.in_(patient_ids),
                   Appointment.starts_at >= start, Appointment.starts_at < end)
        )).all()
        lead_ids = {row[0] for row in leads}
        payments = (await self.session.execute(
            select(AttributionFact.lead_id, RevenueFact.id, RevenueFact.patient_id,
                   RevenueFact.occurred_at, RevenueFact.amount, RevenueFact.currency)
            .join(RevenueFact, RevenueFact.id == AttributionFact.revenue_fact_id)
            .where(AttributionFact.tenant_id == tenant_id,
                   AttributionFact.lead_id.in_(lead_ids),
                   RevenueFact.tenant_id == tenant_id,
                   RevenueFact.recognition_type == "payment",
                   RevenueFact.occurred_at >= start,
                   RevenueFact.occurred_at < end)
        )).all()
        return CampaignJourney(leads, appointments, payments)

    async def upsert_meta_account(
        self, tenant_id: UUID, data: MetaAccountData, attempted_at: datetime
    ) -> MetaAdsAccount:
        statement = insert(MetaAdsAccount).values(
            tenant_id=tenant_id,
            external_account_id=data.external_account_id,
            name=data.name,
            account_status=data.account_status,
            currency=data.currency,
            timezone_name=data.timezone_name,
            last_sync_attempted_at=attempted_at,
        )
        statement = statement.on_conflict_do_update(
            index_elements=["tenant_id", "external_account_id"],
            set_={
                "name": statement.excluded.name,
                "account_status": statement.excluded.account_status,
                "currency": statement.excluded.currency,
                "timezone_name": statement.excluded.timezone_name,
                "last_sync_attempted_at": statement.excluded.last_sync_attempted_at,
                "updated_at": func.now(),
            },
        ).returning(MetaAdsAccount)
        return (await self.session.scalars(statement)).one()

    async def mark_meta_sync_succeeded(
        self, tenant_id: UUID, external_account_id: str, synced_at: datetime
    ) -> None:
        await self.session.execute(
            MetaAdsAccount.__table__.update()
            .where(
                MetaAdsAccount.tenant_id == tenant_id,
                MetaAdsAccount.external_account_id == external_account_id,
            )
            .values(
                last_sync_attempted_at=synced_at,
                last_synced_at=synced_at,
                last_error=None,
                updated_at=func.now(),
            )
        )

    async def mark_meta_sync_failed(
        self,
        tenant_id: UUID,
        external_account_id: str,
        attempted_at: datetime,
        error: str,
    ) -> None:
        statement = insert(MetaAdsAccount).values(
            tenant_id=tenant_id,
            external_account_id=external_account_id,
            name=external_account_id,
            account_status=0,
            currency="---",
            timezone_name="Unknown",
            last_sync_attempted_at=attempted_at,
            last_error=error,
        )
        statement = statement.on_conflict_do_update(
            index_elements=["tenant_id", "external_account_id"],
            set_={
                "last_sync_attempted_at": statement.excluded.last_sync_attempted_at,
                "last_error": statement.excluded.last_error,
                "updated_at": func.now(),
            },
        )
        await self.session.execute(statement)

    async def upsert_meta_campaign_days(
        self,
        tenant_id: UUID,
        account_id: UUID,
        rows: list[MetaCampaignDay],
    ) -> int:
        if not rows:
            return 0
        values = [
            {
                "tenant_id": tenant_id,
                "account_id": account_id,
                "campaign_external_id": row.campaign_external_id,
                "campaign_name": row.campaign_name,
                "status": row.status,
                "effective_status": row.effective_status,
                "metric_date": row.metric_date,
                "spend": row.spend,
                "impressions": row.impressions,
                "reach": row.reach,
                "clicks": row.clicks,
                "unique_clicks": row.unique_clicks,
                "link_clicks": row.link_clicks,
                "outbound_clicks": row.outbound_clicks,
                "landing_page_views": row.landing_page_views,
                "leads": row.leads,
                "purchases": row.purchases,
                "conversations_started": row.conversations_started,
                "messaging_connections": row.messaging_connections,
                "video_plays": row.video_plays,
                "video_thruplays": row.video_thruplays,
                "actions": row.actions,
                "action_values": row.action_values,
                "outbound_clicks_raw": row.outbound_clicks_raw,
            }
            for row in rows
        ]
        statement = insert(MetaCampaignDailyMetric).values(values)
        statement = statement.on_conflict_do_update(
            index_elements=[
                "tenant_id",
                "account_id",
                "campaign_external_id",
                "metric_date",
            ],
            set_={
                "campaign_name": statement.excluded.campaign_name,
                "status": statement.excluded.status,
                "effective_status": statement.excluded.effective_status,
                "spend": statement.excluded.spend,
                "impressions": statement.excluded.impressions,
                "reach": statement.excluded.reach,
                "clicks": statement.excluded.clicks,
                "unique_clicks": statement.excluded.unique_clicks,
                "link_clicks": statement.excluded.link_clicks,
                "outbound_clicks": statement.excluded.outbound_clicks,
                "landing_page_views": statement.excluded.landing_page_views,
                "leads": statement.excluded.leads,
                "purchases": statement.excluded.purchases,
                "conversations_started": statement.excluded.conversations_started,
                "messaging_connections": statement.excluded.messaging_connections,
                "video_plays": statement.excluded.video_plays,
                "video_thruplays": statement.excluded.video_thruplays,
                "actions": statement.excluded.actions,
                "action_values": statement.excluded.action_values,
                "outbound_clicks_raw": statement.excluded.outbound_clicks_raw,
                "updated_at": func.now(),
            },
        )
        await self.session.execute(statement)
        return len(rows)

    async def list_meta_accounts(self, tenant_id: UUID) -> list[MetaAdsAccount]:
        return list(
            (
                await self.session.scalars(
                    select(MetaAdsAccount)
                    .where(MetaAdsAccount.tenant_id == tenant_id)
                    .order_by(MetaAdsAccount.name)
                )
            ).all()
        )

    async def meta_campaign_totals(
        self,
        tenant_id: UUID,
        date_from: date,
        date_to: date,
        account_external_id: str | None = None,
    ) -> list[MetaCampaignTotals]:
        statement = (
            select(
                    MetaAdsAccount.external_account_id,
                    MetaAdsAccount.name,
                    MetaAdsAccount.currency,
                    MetaCampaignDailyMetric.campaign_external_id,
                    MetaCampaignDailyMetric.campaign_name,
                    func.max(MetaCampaignDailyMetric.status),
                    func.max(MetaCampaignDailyMetric.effective_status),
                    func.sum(MetaCampaignDailyMetric.spend),
                    func.sum(MetaCampaignDailyMetric.impressions),
                    func.sum(MetaCampaignDailyMetric.clicks),
                    func.sum(MetaCampaignDailyMetric.unique_clicks),
                    func.sum(MetaCampaignDailyMetric.link_clicks),
                    func.sum(MetaCampaignDailyMetric.outbound_clicks),
                    func.sum(MetaCampaignDailyMetric.landing_page_views),
                    func.sum(MetaCampaignDailyMetric.leads),
                    func.sum(MetaCampaignDailyMetric.purchases),
                    func.sum(MetaCampaignDailyMetric.conversations_started),
                    func.sum(MetaCampaignDailyMetric.messaging_connections),
                    func.sum(MetaCampaignDailyMetric.video_plays),
                    func.sum(MetaCampaignDailyMetric.video_thruplays),
            )
                .join(
                    MetaAdsAccount,
                    MetaAdsAccount.id == MetaCampaignDailyMetric.account_id,
                )
                .where(
                    MetaCampaignDailyMetric.tenant_id == tenant_id,
                    MetaCampaignDailyMetric.metric_date >= date_from,
                    MetaCampaignDailyMetric.metric_date <= date_to,
                )
                .group_by(
                    MetaAdsAccount.external_account_id,
                    MetaAdsAccount.name,
                    MetaAdsAccount.currency,
                    MetaCampaignDailyMetric.campaign_external_id,
                    MetaCampaignDailyMetric.campaign_name,
                )
                .order_by(func.sum(MetaCampaignDailyMetric.spend).desc())
        )
        if account_external_id:
            statement = statement.where(
                MetaAdsAccount.external_account_id == account_external_id
            )
        rows = (await self.session.execute(statement)).all()
        return [
            MetaCampaignTotals(
                account_external_id=row[0],
                account_name=row[1],
                currency=row[2],
                campaign_external_id=row[3],
                campaign_name=row[4],
                status=row[5] or "UNKNOWN",
                effective_status=row[6] or "UNKNOWN",
                spend=Decimal(row[7] or 0),
                impressions=int(row[8] or 0),
                clicks=int(row[9] or 0),
                unique_clicks=int(row[10] or 0),
                link_clicks=int(row[11] or 0),
                outbound_clicks=int(row[12] or 0),
                landing_page_views=int(row[13] or 0),
                leads=int(row[14] or 0),
                purchases=int(row[15] or 0),
                conversations_started=int(row[16] or 0),
                messaging_connections=int(row[17] or 0),
                video_plays=int(row[18] or 0),
                video_thruplays=int(row[19] or 0),
            )
            for row in rows
        ]

    @staticmethod
    def _start(value: date) -> datetime:
        return datetime.combine(value, time.min, tzinfo=timezone.utc)

    @staticmethod
    def _end(value: date) -> datetime:
        return datetime.combine(value + timedelta(days=1), time.min, tzinfo=timezone.utc)
