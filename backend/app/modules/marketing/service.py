from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from app.core.errors import AppError
from app.modules.auth.models import User, UserRole
from app.modules.marketing.repository import CampaignJourney, MarketingRepository
from app.modules.marketing.meta_client import MetaAdsClient, MetaAdsError
from app.modules.marketing.schemas import (
    MarketingOverviewResponse,
    MarketingSourcePerformance,
    MetaCampaignFunnel,
    MetaFunnelResponse,
    MetaAdsAccountResponse,
    MetaAccountPerformance,
    MetaAdsOverviewResponse,
    MetaAdsReconciliationResponse,
    MetaAdsStatusResponse,
    MetaAdsSyncResponse,
    MetaAccountReconciliation,
    MetaCampaignAlert,
    MetaBudgetRecommendation,
    MetaCampaignPerformance,
    MetaPeriodComparison,
    MetaReconciliationMetrics,
)


class MarketingService:
    def __init__(
        self,
        repository: MarketingRepository,
        meta_client: MetaAdsClient | None = None,
        meta_account_ids: list[str] | None = None,
        meta_attribution_windows: list[str] | None = None,
        meta_action_report_time: str = "impression",
        meta_auto_sync_enabled: bool = False,
    ) -> None:
        self.repository = repository
        self.meta_client = meta_client
        self.meta_account_ids = meta_account_ids or []
        self.meta_attribution_windows = meta_attribution_windows or ["7d_click", "1d_view"]
        self.meta_action_report_time = meta_action_report_time
        self.meta_auto_sync_enabled = meta_auto_sync_enabled

    async def overview(
        self, user: User, date_from: date, date_to: date, branch_id: UUID | None
    ) -> MarketingOverviewResponse:
        if user.role not in {UserRole.OWNER, UserRole.MANAGER}:
            raise AppError("FORBIDDEN", "Marketing analytics are not available for this role", 403)
        if date_from > date_to:
            raise AppError("INVALID_DATE_RANGE", "date_from must not be after date_to", 422)
        allowed = {link.branch_id for link in user.branch_links}
        if branch_id and allowed and branch_id not in allowed:
            raise AppError("BRANCH_FORBIDDEN", "Branch is outside your access scope", 403)
        totals = await self.repository.overview(user.tenant_id, date_from, date_to, branch_id)
        sources = sorted(set(totals.spend_by_source) | set(totals.revenue_by_source))
        items = []
        for source in sources:
            spend = totals.spend_by_source.get(source, Decimal("0"))
            revenue = totals.revenue_by_source.get(source, Decimal("0"))
            spend_currency = totals.spend_currency_by_source.get(source)
            revenue_currency = totals.revenue_currency_by_source.get(source)
            comparable = bool(revenue and spend_currency and spend_currency == revenue_currency)
            items.append(
                MarketingSourcePerformance(
                    source=source,
                    spend_currency=spend_currency,
                    revenue_currency=revenue_currency,
                    spend=spend,
                    attributed_revenue=revenue,
                    roas=revenue / spend if spend and comparable else None,
                )
            )
        total_spend = sum((item.spend for item in items), Decimal("0"))
        total_revenue = sum((item.attributed_revenue for item in items), Decimal("0"))
        currencies = {
            currency for currency in (
                *totals.spend_currency_by_source.values(),
                *totals.revenue_currency_by_source.values(),
            ) if currency
        }
        total_currency = next(iter(currencies)) if len(currencies) == 1 else None
        comparable_total = bool(total_revenue and total_currency and all(
            item.spend_currency == item.revenue_currency == total_currency
            for item in items if item.attributed_revenue
        ))
        return MarketingOverviewResponse(
            total_spend=total_spend,
            total_attributed_revenue=total_revenue,
            roas=total_revenue / total_spend if total_spend and comparable_total else None,
            # ROMI (return on marketing investment): profit from attributed
            # revenue net of spend, relative to spend. None (not -100%) when
            # there was no spend to divide by.
            romi=(total_revenue - total_spend) / total_spend if total_spend and comparable_total else None,
            currency=total_currency,
            sources=items,
            date_from=date_from,
            date_to=date_to,
            branch_id=branch_id,
            data_as_of=totals.data_as_of,
        )

    async def meta_funnel(
        self, user: User, date_from: date, date_to: date,
        account_id: str | None = None,
    ) -> MetaFunnelResponse:
        self._require_marketing_role(user)
        self._validate_dates(date_from, date_to, maximum_days=90)
        campaigns = await self.repository.meta_campaign_totals(
            user.tenant_id, date_from, date_to, account_id
        )
        journey = await self.repository.campaign_journey(
            user.tenant_id, date_from, date_to
        )
        return MetaFunnelResponse(
            date_from=date_from, date_to=date_to,
            campaigns=self._build_funnel(campaigns, journey),
        )

    @staticmethod
    def _build_funnel(campaigns, journey: CampaignJourney) -> list[MetaCampaignFunnel]:
        from collections import defaultdict

        lead_by_id = {row[0]: row for row in journey.leads}
        patient_leads = defaultdict(list)
        for row in journey.leads:
            if row[1] is not None:
                patient_leads[row[1]].append(row)
        for rows in patient_leads.values():
            rows.sort(key=lambda row: (row[2], str(row[0])))

        booked, visited, first_visit = set(), set(), {}
        for appointment_id, patient_id, starts_at, has_reception, status in journey.appointments:
            eligible = [row for row in patient_leads[patient_id] if row[2] <= starts_at]
            if not eligible:
                continue
            lead_id = eligible[-1][0]
            if status not in {"cancelled", "no_show"}:
                booked.add(lead_id)
            if has_reception:
                visited.add(lead_id)
                first_visit[lead_id] = min(first_visit.get(lead_id, starts_at), starts_at)

        paid = set()
        revenue = defaultdict(lambda: Decimal("0"))
        currencies = defaultdict(set)
        seen_payments = set()
        for lead_id, payment_id, patient_id, occurred_at, amount, currency in journey.payments:
            lead = lead_by_id.get(lead_id)
            if (lead is None or lead[1] != patient_id
                    or lead_id not in first_visit
                    or occurred_at < first_visit[lead_id]
                    or payment_id in seen_payments):
                continue
            seen_payments.add(payment_id)
            campaign_id = lead[3]
            revenue[campaign_id] += Decimal(amount)
            currencies[campaign_id].add(currency)
            if amount > 0:
                paid.add(lead_id)

        results = []
        for campaign in campaigns:
            campaign_id = campaign.campaign_external_id
            leads = [row for row in journey.leads if row[3] == campaign_id]
            lead_ids = {row[0] for row in leads}
            bookings = len(lead_ids & booked)
            visits = len(lead_ids & visited)
            payers = len(lead_ids & paid)
            revenue_currency = next(iter(currencies[campaign_id])) if len(currencies[campaign_id]) == 1 else None
            comparable = revenue_currency == campaign.currency and payers > 0
            gap = (
                "Нет лидов с идентификатором кампании в CRM"
                if not leads else
                "Не все лиды сопоставлены с пациентами 1С"
                if any(row[1] is None for row in leads) else
                "Показатели лидов Meta и CRM расходятся; проверьте определения и метки"
                if campaign.leads > len(leads) else
                "Нет подтверждённых визитов в 1С"
                if not visits else
                "После визита нет подтверждённой оплаты в 1С"
                if not payers else
                "Валюты расходов и оплат различаются или смешаны"
                if not comparable else None
            )
            results.append(MetaCampaignFunnel(
                account_external_id=campaign.account_external_id,
                campaign_external_id=campaign_id,
                campaign_name=campaign.campaign_name,
                sample_lead_ids=[row[0] for row in sorted(
                    leads, key=lambda row: (row[2], str(row[0]))
                )[:10]],
                spend=campaign.spend, spend_currency=campaign.currency,
                meta_leads=campaign.leads, matched_leads=len(leads),
                booked_leads=bookings, visited_leads=visits, paid_leads=payers,
                confirmed_revenue=revenue[campaign_id] if len(currencies[campaign_id]) <= 1 else None,
                revenue_currency=revenue_currency,
                cpl=campaign.spend / campaign.leads if campaign.leads else None,
                cost_per_booking=campaign.spend / bookings if bookings else None,
                cac=campaign.spend / payers if payers else None,
                lead_to_booking=Decimal(bookings) / len(leads) if leads else None,
                booking_to_visit=Decimal(visits) / bookings if bookings else None,
                visit_to_payment=Decimal(payers) / visits if visits else None,
                romi=(revenue[campaign_id] - campaign.spend) / campaign.spend
                if comparable and campaign.spend else None,
                data_gap=gap,
            ))
        return results

    async def meta_status(self, user: User) -> MetaAdsStatusResponse:
        self._require_marketing_role(user)
        accounts = await self.repository.list_meta_accounts(user.tenant_id)
        timestamps = [item.last_synced_at for item in accounts if item.last_synced_at]
        attempts = [
            item.last_sync_attempted_at
            for item in accounts
            if item.last_sync_attempted_at
        ]
        return MetaAdsStatusResponse(
            configured=self.meta_client is not None and bool(self.meta_account_ids),
            requested_account_ids=self.meta_account_ids,
            accounts=[MetaAdsAccountResponse.model_validate(item) for item in accounts],
            attribution_windows=self.meta_attribution_windows,
            action_report_time=self.meta_action_report_time,
            auto_sync_enabled=self.meta_auto_sync_enabled,
            last_sync_attempted_at=max(attempts) if attempts else None,
            last_synced_at=max(timestamps) if timestamps else None,
        )

    async def sync_meta(
        self, user: User, date_from: date, date_to: date
    ) -> MetaAdsSyncResponse:
        if user.role != UserRole.OWNER:
            raise AppError("FORBIDDEN", "Only the owner can synchronize Meta Ads", 403)
        return await self.sync_meta_for_tenant(user.tenant_id, date_from, date_to)

    async def sync_meta_for_tenant(
        self, tenant_id: UUID, date_from: date, date_to: date
    ) -> MetaAdsSyncResponse:
        self._validate_dates(date_from, date_to, maximum_days=90)
        if self.meta_client is None or not self.meta_account_ids:
            raise AppError(
                "META_NOT_CONFIGURED",
                "Meta Ads secrets are not configured on the backend",
                503,
            )

        synced_at = datetime.now(UTC)
        rows_received = 0
        rows_written = 0
        period_days = (date_to - date_from).days + 1
        comparison_date_from = date_from - timedelta(days=period_days)
        try:
            for account_id in self.meta_account_ids:
                account_data = await self.meta_client.account(account_id)
                account = await self.repository.upsert_meta_account(
                    tenant_id, account_data, synced_at
                )
                rows = await self.meta_client.campaign_days(
                    account_id, comparison_date_from, date_to
                )
                rows_received += len(rows)
                rows_written += await self.repository.upsert_meta_campaign_days(
                    tenant_id, account.id, rows
                )
                await self.repository.mark_meta_sync_succeeded(
                    tenant_id, account_id, synced_at
                )
            for ad_id in await self.repository.unresolved_meta_ad_ids(tenant_id):
                try:
                    await self.repository.enrich_meta_ad(
                        tenant_id, await self.meta_client.ad_attribution(ad_id)
                    )
                except MetaAdsError:
                    # Campaign metrics remain usable. Unresolvable/expired ad
                    # identifiers stay explicitly unattributed and retry later.
                    continue
        except MetaAdsError as exc:
            await self.repository.mark_meta_sync_failed(
                tenant_id, account_id, synced_at, str(exc)
            )
            # Error health must survive the request rollback so the UI can explain
            # why fresh data is unavailable. Successful rows from earlier accounts
            # are idempotent and safe to keep as well.
            await self.repository.commit()
            raise AppError(
                "META_SYNC_FAILED",
                str(exc),
                502,
                details={"account_id": account_id},
            ) from exc

        return MetaAdsSyncResponse(
            status="completed",
            accounts_synced=len(self.meta_account_ids),
            rows_received=rows_received,
            rows_written=rows_written,
            date_from=date_from,
            date_to=date_to,
            synced_at=synced_at,
        )

    async def meta_overview(
        self,
        user: User,
        date_from: date,
        date_to: date,
        account_id: str | None = None,
    ) -> MetaAdsOverviewResponse:
        self._require_marketing_role(user)
        self._validate_dates(date_from, date_to, maximum_days=366)
        all_rows = await self.repository.meta_campaign_totals(
            user.tenant_id, date_from, date_to, None
        )
        accounts = await self.repository.list_meta_accounts(user.tenant_id)
        known_accounts = {item.external_account_id for item in accounts}
        if account_id and account_id not in known_accounts:
            raise AppError(
                "META_ACCOUNT_NOT_FOUND",
                "The selected Meta Ads account has no data in this tenant",
                404,
            )
        rows = (
            [row for row in all_rows if row.account_external_id == account_id]
            if account_id
            else all_rows
        )
        campaign_attribution = await self.repository.campaign_attribution_totals(
            user.tenant_id, date_from, date_to
        )
        period_days = (date_to - date_from).days + 1
        previous_date_to = date_from - timedelta(days=1)
        previous_date_from = previous_date_to - timedelta(days=period_days - 1)
        all_previous_rows = await self.repository.meta_campaign_totals(
            user.tenant_id, previous_date_from, previous_date_to, None
        )
        previous_rows = (
            [
                row
                for row in all_previous_rows
                if row.account_external_id == account_id
            ]
            if account_id
            else all_previous_rows
        )
        currencies = {row.currency for row in rows}
        if len(currencies) > 1:
            raise AppError(
                "META_MIXED_CURRENCIES",
                "Meta accounts use different currencies and cannot be summed",
                409,
            )
        campaigns = [
            MetaCampaignPerformance(
                account_external_id=row.account_external_id,
                account_name=row.account_name,
                currency=row.currency,
                campaign_external_id=row.campaign_external_id,
                campaign_name=row.campaign_name,
                status=row.status,
                effective_status=row.effective_status,
                spend=row.spend,
                impressions=row.impressions,
                clicks=row.clicks,
                unique_clicks=row.unique_clicks,
                link_clicks=row.link_clicks,
                outbound_clicks=row.outbound_clicks,
                landing_page_views=row.landing_page_views,
                leads=row.leads,
                purchases=row.purchases,
                conversations_started=row.conversations_started,
                messaging_connections=row.messaging_connections,
                video_plays=row.video_plays,
                video_thruplays=row.video_thruplays,
                ctr=self._ratio(row.clicks, row.impressions),
                cpc=self._ratio(row.spend, row.clicks),
                cpm=self._ratio(row.spend * 1000, row.impressions),
                cost_per_lead=self._ratio(row.spend, row.leads),
                cost_per_conversation=self._ratio(
                    row.spend, row.conversations_started
                ),
                click_to_conversation_rate=self._ratio(
                    row.conversations_started, row.link_clicks
                ),
                landing_page_view_rate=self._ratio(
                    row.landing_page_views, row.outbound_clicks
                ),
                video_thruplay_rate=self._ratio(
                    row.video_thruplays, row.video_plays
                ),
                attributed_revenue=campaign_attribution.get(
                    row.campaign_external_id, (Decimal("0"), 0, None)
                )[0],
                attributed_leads=campaign_attribution.get(
                    row.campaign_external_id, (Decimal("0"), 0, None)
                )[1],
                attributed_revenue_currency=campaign_attribution.get(
                    row.campaign_external_id, (Decimal("0"), 0, None)
                )[2],
                roas=(
                    campaign_attribution.get(row.campaign_external_id, (Decimal("0"), 0, None))[0]
                    / row.spend
                    if row.spend
                    and campaign_attribution.get(row.campaign_external_id, (Decimal("0"), 0, None))[0]
                    and campaign_attribution.get(row.campaign_external_id, (Decimal("0"), 0, None))[2]
                    == row.currency
                    else None
                ),
                romi=(
                    (campaign_attribution.get(row.campaign_external_id, (Decimal("0"), 0, None))[0] - row.spend)
                    / row.spend
                    if row.spend
                    and campaign_attribution.get(row.campaign_external_id, (Decimal("0"), 0, None))[0]
                    and campaign_attribution.get(row.campaign_external_id, (Decimal("0"), 0, None))[2]
                    == row.currency
                    else None
                ),
                attribution_confidence=(
                    Decimal("1")
                    if campaign_attribution.get(row.campaign_external_id, (Decimal("0"), 0, None))[1]
                    else None
                ),
            )
            for row in rows
        ]
        total_spend = sum((row.spend for row in rows), Decimal("0"))
        impressions = sum(row.impressions for row in rows)
        clicks = sum(row.clicks for row in rows)
        unique_clicks = sum(row.unique_clicks for row in rows)
        link_clicks = sum(row.link_clicks for row in rows)
        outbound_clicks = sum(row.outbound_clicks for row in rows)
        landing_page_views = sum(row.landing_page_views for row in rows)
        leads = sum(row.leads for row in rows)
        purchases = sum(row.purchases for row in rows)
        conversations = sum(row.conversations_started for row in rows)
        messaging_connections = sum(row.messaging_connections for row in rows)
        video_plays = sum(row.video_plays for row in rows)
        video_thruplays = sum(row.video_thruplays for row in rows)
        previous_spend = sum(
            (row.spend for row in previous_rows), Decimal("0")
        )
        previous_conversations = sum(
            row.conversations_started for row in previous_rows
        )
        previous_leads = sum(row.leads for row in previous_rows)
        previous_cost_per_conversation = self._ratio(
            previous_spend, previous_conversations
        )
        cost_per_conversation = self._ratio(total_spend, conversations)
        account_groups: dict[str, list] = {}
        for row in all_rows:
            account_groups.setdefault(row.account_external_id, []).append(row)
        account_performance = []
        for external_id, account_rows in account_groups.items():
            account_spend = sum((row.spend for row in account_rows), Decimal("0"))
            account_impressions = sum(row.impressions for row in account_rows)
            account_clicks = sum(row.clicks for row in account_rows)
            account_conversations = sum(
                row.conversations_started for row in account_rows
            )
            account_performance.append(
                MetaAccountPerformance(
                    account_external_id=external_id,
                    account_name=account_rows[0].account_name,
                    currency=account_rows[0].currency,
                    spend=account_spend,
                    impressions=account_impressions,
                    clicks=account_clicks,
                    conversations_started=account_conversations,
                    leads=sum(row.leads for row in account_rows),
                    ctr=self._ratio(account_clicks, account_impressions),
                    cpc=self._ratio(account_spend, account_clicks),
                    cost_per_conversation=self._ratio(
                        account_spend, account_conversations
                    ),
                )
            )
        timestamps = [item.last_synced_at for item in accounts if item.last_synced_at]
        alerts = self._campaign_alerts(
            campaigns, cost_per_conversation
        )
        recommendations = self._budget_recommendations(campaigns)
        return MetaAdsOverviewResponse(
            total_spend=total_spend,
            currency=next(iter(currencies)) if currencies else None,
            impressions=impressions,
            clicks=clicks,
            unique_clicks=unique_clicks,
            link_clicks=link_clicks,
            outbound_clicks=outbound_clicks,
            landing_page_views=landing_page_views,
            leads=leads,
            purchases=purchases,
            conversations_started=conversations,
            messaging_connections=messaging_connections,
            video_plays=video_plays,
            video_thruplays=video_thruplays,
            ctr=self._ratio(clicks, impressions),
            cpc=self._ratio(total_spend, clicks),
            cpm=self._ratio(total_spend * 1000, impressions),
            cost_per_lead=self._ratio(total_spend, leads),
            cost_per_conversation=cost_per_conversation,
            click_to_conversation_rate=self._ratio(
                conversations, link_clicks
            ),
            landing_page_view_rate=self._ratio(
                landing_page_views, outbound_clicks
            ),
            video_thruplay_rate=self._ratio(
                video_thruplays, video_plays
            ),
            selected_account_id=account_id,
            comparison=MetaPeriodComparison(
                previous_date_from=previous_date_from,
                previous_date_to=previous_date_to,
                total_spend=previous_spend,
                conversations_started=previous_conversations,
                leads=previous_leads,
                cost_per_conversation=previous_cost_per_conversation,
                spend_change=self._change(total_spend, previous_spend),
                conversations_change=self._change(
                    conversations, previous_conversations
                ),
                leads_change=self._change(leads, previous_leads),
                cost_per_conversation_change=self._change(
                    cost_per_conversation, previous_cost_per_conversation
                ),
            ),
            alerts=alerts,
            recommendations=recommendations,
            accounts=sorted(
                account_performance, key=lambda item: item.spend, reverse=True
            ),
            campaigns=campaigns,
            date_from=date_from,
            date_to=date_to,
            data_as_of=max(timestamps) if timestamps else None,
        )

    async def reconcile_meta(
        self, user: User, date_from: date, date_to: date
    ) -> MetaAdsReconciliationResponse:
        self._require_marketing_role(user)
        self._validate_dates(date_from, date_to, maximum_days=90)
        if self.meta_client is None or not self.meta_account_ids:
            raise AppError(
                "META_NOT_CONFIGURED",
                "Meta Ads secrets are not configured on the backend",
                503,
            )

        local_rows = await self.repository.meta_campaign_totals(
            user.tenant_id, date_from, date_to, None
        )
        results: list[MetaAccountReconciliation] = []
        try:
            for account_id in self.meta_account_ids:
                live_rows = await self.meta_client.campaign_days(
                    account_id, date_from, date_to
                )
                local = self._reconciliation_metrics(
                    row for row in local_rows if row.account_external_id == account_id
                )
                live = self._reconciliation_metrics(live_rows)
                difference = MetaReconciliationMetrics(
                    spend=live.spend - local.spend,
                    impressions=live.impressions - local.impressions,
                    clicks=live.clicks - local.clicks,
                    leads=live.leads - local.leads,
                    conversations_started=(
                        live.conversations_started - local.conversations_started
                    ),
                )
                matches = (
                    abs(difference.spend) <= Decimal("0.01")
                    and difference.impressions == 0
                    and difference.clicks == 0
                    and difference.leads == 0
                    and difference.conversations_started == 0
                )
                results.append(
                    MetaAccountReconciliation(
                        account_external_id=account_id,
                        local=local,
                        live=live,
                        difference=difference,
                        matches=matches,
                    )
                )
        except MetaAdsError as exc:
            raise AppError("META_RECONCILIATION_FAILED", str(exc), 502) from exc

        matches = all(item.matches for item in results)
        return MetaAdsReconciliationResponse(
            status="matched" if matches else "mismatch",
            matches=matches,
            accounts=results,
            attribution_windows=self.meta_attribution_windows,
            action_report_time=self.meta_action_report_time,
            date_from=date_from,
            date_to=date_to,
            checked_at=datetime.now(UTC),
        )

    @staticmethod
    def _require_marketing_role(user: User) -> None:
        if user.role not in {UserRole.OWNER, UserRole.MANAGER}:
            raise AppError(
                "FORBIDDEN", "Marketing analytics are not available for this role", 403
            )

    @staticmethod
    def _validate_dates(
        date_from: date, date_to: date, *, maximum_days: int
    ) -> None:
        if date_from > date_to:
            raise AppError("INVALID_DATE_RANGE", "date_from must not be after date_to", 422)
        if (date_to - date_from).days + 1 > maximum_days:
            raise AppError(
                "DATE_RANGE_TOO_LARGE",
                f"Date range cannot exceed {maximum_days} days",
                422,
            )

    @staticmethod
    def _ratio(numerator, denominator) -> Decimal | None:
        if not denominator:
            return None
        return Decimal(numerator) / Decimal(denominator)

    @staticmethod
    def _reconciliation_metrics(rows) -> MetaReconciliationMetrics:
        rows = list(rows)
        return MetaReconciliationMetrics(
            spend=sum((row.spend for row in rows), Decimal("0")),
            impressions=sum(row.impressions for row in rows),
            clicks=sum(row.clicks for row in rows),
            leads=sum(row.leads for row in rows),
            conversations_started=sum(row.conversations_started for row in rows),
        )

    @staticmethod
    def _change(current, previous) -> Decimal | None:
        if current is None or previous is None or not previous:
            return None
        return (Decimal(current) - Decimal(previous)) / Decimal(previous)

    @staticmethod
    def _campaign_alerts(
        campaigns: list[MetaCampaignPerformance],
        average_cost_per_conversation: Decimal | None,
    ) -> list[MetaCampaignAlert]:
        alerts: list[MetaCampaignAlert] = []
        for campaign in campaigns:
            if campaign.effective_status not in {"ACTIVE", "UNKNOWN"}:
                continue
            common = {
                "account_external_id": campaign.account_external_id,
                "campaign_external_id": campaign.campaign_external_id,
                "campaign_name": campaign.campaign_name,
            }
            if (
                campaign.spend > 0
                and campaign.conversations_started == 0
                and campaign.leads == 0
            ):
                alerts.append(
                    MetaCampaignAlert(
                        severity="critical",
                        code="SPEND_WITHOUT_RESULTS",
                        title="Расход без обращений",
                        description=(
                            f"Кампания потратила {campaign.spend} "
                            f"{campaign.currency}, но Meta не зафиксировала "
                            "ни диалогов, ни лидов."
                        ),
                        **common,
                    )
                )
                continue
            if (
                average_cost_per_conversation
                and campaign.cost_per_conversation
                and campaign.conversations_started >= 3
                and campaign.cost_per_conversation
                > average_cost_per_conversation * Decimal("1.5")
            ):
                alerts.append(
                    MetaCampaignAlert(
                        severity="warning",
                        code="HIGH_CONVERSATION_COST",
                        title="Диалог заметно дороже среднего",
                        description=(
                            "Цена диалога этой кампании более чем на 50% "
                            "выше среднего по выбранному периоду."
                        ),
                        **common,
                    )
                )
            if (
                campaign.outbound_clicks >= 10
                and campaign.landing_page_views == 0
            ):
                alerts.append(
                    MetaCampaignAlert(
                        severity="warning",
                        code="LANDING_TRACKING_GAP",
                        title="Переходы есть, просмотров страницы нет",
                        description=(
                            "Проверьте посадочную страницу и Pixel: Meta "
                            "фиксирует исходящие клики, но не видит загрузку страницы."
                        ),
                        **common,
                    )
                )
        order = {"critical": 0, "warning": 1}
        return sorted(alerts, key=lambda item: order.get(item.severity, 2))

    @classmethod
    def _budget_recommendations(
        cls, campaigns: list[MetaCampaignPerformance]
    ) -> list[MetaBudgetRecommendation]:
        """Rank campaigns using only attributable Meta outcomes.

        Until CRM/1C attribution is connected, a "result" means a WhatsApp
        conversation when available, otherwise a Meta lead. Recommendations
        are deliberately conservative and never pretend clicks are revenue.
        """
        rows: list[dict] = []
        for campaign in campaigns:
            if campaign.effective_status not in {"ACTIVE", "UNKNOWN"}:
                continue
            metric = (
                "WhatsApp-диалоги"
                if campaign.conversations_started > 0
                else "лиды Meta"
            )
            results = (
                campaign.conversations_started
                if campaign.conversations_started > 0
                else campaign.leads
            )
            rows.append(
                {
                    "campaign": campaign,
                    "metric": metric,
                    "results": results,
                    "cost": cls._ratio(campaign.spend, results),
                }
            )
        productive = [row for row in rows if row["results"] > 0 and row["cost"]]
        benchmark = (
            sum((row["campaign"].spend for row in productive), Decimal("0"))
            / sum(row["results"] for row in productive)
            if productive
            else None
        )
        scored: list[tuple[float, dict, str, int, str]] = []
        for row in rows:
            campaign = row["campaign"]
            results = row["results"]
            cost = row["cost"]
            if campaign.spend <= 0:
                score, action, change, reason = 0, "insufficient_data", 0, (
                    "Нет расходов за выбранный период — оценивать эффективность рано."
                )
            elif results == 0:
                score, action, change, reason = 0, "pause", -100, (
                    "Есть расход, но Meta не зафиксировала ни диалогов, ни лидов. "
                    "Остановите кампанию и проверьте креатив, оффер и отслеживание."
                )
            elif not benchmark or not cost:
                score, action, change, reason = 50, "keep", 0, (
                    "Есть первые результаты, но пока недостаточно данных для перераспределения."
                )
            else:
                efficiency = float(benchmark / cost)
                score = max(1, min(100, round(50 * efficiency)))
                if results >= 3 and efficiency >= 1.25:
                    action, change, reason = "increase", 20, (
                        f"Цена результата на {round((1 - float(cost / benchmark)) * 100)}% "
                        "ниже среднего. Увеличивайте бюджет постепенно и контролируйте цену."
                    )
                elif efficiency <= 0.7:
                    action, change, reason = "reduce", -20, (
                        f"Цена результата на {round((float(cost / benchmark) - 1) * 100)}% "
                        "выше среднего. Перенесите часть бюджета в более сильную кампанию."
                    )
                else:
                    action, change, reason = "keep", 0, (
                        "Эффективность близка к средней. Сохраните бюджет и продолжайте наблюдение."
                    )
            scored.append((score, row, action, change, reason))
        scored.sort(key=lambda item: (item[0], item[1]["results"]), reverse=True)
        return [
            MetaBudgetRecommendation(
                rank=index,
                action=action,
                account_external_id=row["campaign"].account_external_id,
                campaign_external_id=row["campaign"].campaign_external_id,
                campaign_name=row["campaign"].campaign_name,
                score=score,
                result_metric=row["metric"],
                results=row["results"],
                cost_per_result=row["cost"],
                suggested_budget_change_percent=change,
                reason=reason,
            )
            for index, (score, row, action, change, reason) in enumerate(scored, 1)
        ]
