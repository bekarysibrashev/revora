from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.marketing.repository import CampaignJourney, MarketingRepository
from app.modules.marketing.service import MarketingService


def campaign(campaign_id: str, currency: str = "KZT", leads: int = 2):
    return SimpleNamespace(
        account_external_id="act_1", campaign_external_id=campaign_id,
        campaign_name=campaign_id, spend=Decimal("100"), currency=currency,
        leads=leads,
    )


def test_funnel_requires_visit_before_payment_and_deduplicates_leads():
    day = datetime(2026, 12, 1, tzinfo=UTC)
    patient = uuid4()
    first, second, unmatched = uuid4(), uuid4(), uuid4()
    journey = CampaignJourney(
        leads=[
            (first, patient, day, "campaign-a"),
            (second, patient, day + timedelta(hours=2), "campaign-b"),
            (unmatched, None, day, "campaign-a"),
        ],
        appointments=[
            (uuid4(), patient, day + timedelta(hours=1), True, "completed"),
            (uuid4(), patient, day + timedelta(hours=3), True, "completed"),
        ],
        payments=[
            (second, uuid4(), patient, day + timedelta(hours=2, minutes=30), Decimal("50"), "KZT"),
            (second, uuid4(), patient, day + timedelta(hours=4), Decimal("300"), "KZT"),
        ],
    )
    first_result, second_result = MarketingService._build_funnel(
        [campaign("campaign-a"), campaign("campaign-b")], journey
    )
    assert (first_result.matched_leads, first_result.visited_leads,
            first_result.paid_leads, first_result.linked_patient_payment) == (2, 1, 0, 0)
    assert first_result.romi is None
    assert set(first_result.sample_lead_ids) == {first, unmatched}
    assert (second_result.booked_leads, second_result.visited_leads,
            second_result.paid_leads, second_result.linked_patient_payment) == (1, 1, 1, 300)
    assert second_result.cac == 100
    assert second_result.romi is None


def test_funnel_does_not_combine_different_currencies():
    day = datetime(2026, 12, 1, tzinfo=UTC)
    lead_id, patient_id = uuid4(), uuid4()
    result = MarketingService._build_funnel(
        [campaign("campaign-a", "USD", leads=1)],
        CampaignJourney(
            [(lead_id, patient_id, day, "campaign-a")],
            [(uuid4(), patient_id, day + timedelta(hours=1), True, "completed")],
            [(lead_id, uuid4(), patient_id, day + timedelta(hours=2), Decimal("1000"), "KZT")],
        ),
    )[0]
    assert result.linked_patient_payment == 1000
    assert result.revenue_currency == "KZT"
    assert result.romi is None
    assert "Валюты" in result.data_gap


def test_funnel_does_not_sum_mixed_payment_currencies():
    day = datetime(2026, 12, 1, tzinfo=UTC)
    lead_id, patient_id = uuid4(), uuid4()
    result = MarketingService._build_funnel(
        [campaign("campaign-a", leads=1)],
        CampaignJourney(
            [(lead_id, patient_id, day, "campaign-a")],
            [(uuid4(), patient_id, day + timedelta(hours=1), True, "completed")],
            [
                (lead_id, uuid4(), patient_id, day + timedelta(hours=2), Decimal("100"), "KZT"),
                (lead_id, uuid4(), patient_id, day + timedelta(hours=3), Decimal("10"), "USD"),
            ],
        ),
    )[0]
    assert result.linked_patient_payment is None
    assert result.revenue_currency is None
    assert result.romi is None


@pytest.mark.asyncio
async def test_overview_counts_only_payments_after_confirmed_visit():
    statements = []

    class Session:
        async def execute(self, statement):
            statements.append(str(statement.compile(dialect=postgresql.dialect())))
            return SimpleNamespace(all=lambda: [])

    await MarketingRepository(Session()).overview(
        uuid4(), day := datetime(2026, 12, 1, tzinfo=UTC).date(), day, None
    )
    revenue_sql = statements[1]
    assert "recognition_type" in revenue_sql
    assert "EXISTS (SELECT appointments.id" in revenue_sql
    assert "has_reception IS true" in revenue_sql
    assert "appointments.starts_at <= revenue_facts.occurred_at" in revenue_sql
