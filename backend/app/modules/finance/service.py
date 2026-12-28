"""Role-aware financial analytics use cases."""

from dataclasses import asdict
from datetime import date
from decimal import Decimal
from uuid import UUID

from app.core.errors import AppError
from app.modules.auth.models import User, UserRole
from app.modules.finance.repository import CashFlowTotals, FinanceRepository, PnlTotals
from app.modules.reports.card_status import is_full_coverage
from app.modules.finance.schemas import (
    AnalyticsMeta,
    CashFlowResponse,
    CoverageInfoResponse,
    FinanceSummaryResponse,
    PnlResponse,
)


def _coverage_response(totals: "PnlTotals | CashFlowTotals") -> dict[str, CoverageInfoResponse]:
    return {code: CoverageInfoResponse(**asdict(info)) for code, info in totals.coverage.items()}


class FinanceService:
    def __init__(self, repository: FinanceRepository) -> None:
        self.repository = repository

    async def pnl(
        self, user: User, date_from: date, date_to: date, branch_id: UUID | None
    ) -> PnlResponse:
        self._validate(user, date_from, date_to, branch_id)
        totals = await self.repository.pnl_totals(user.tenant_id, date_from, date_to, branch_id)
        imported_expenses = (
            totals.variable_expenses + totals.fixed_expenses + totals.uncategorized_expenses
        )
        # Payroll is a separate canonical 1C fact and is added exactly once;
        # the generic expense import rejects salary categories.
        total_expenses = imported_expenses + totals.payroll_accrual
        gross_profit = totals.revenue_accrual - totals.variable_expenses
        net_profit = totals.revenue_accrual - total_expenses
        # Operating profit excludes uncategorized expenses (which are, by
        # definition, not yet attributed to a known cost line) rather than
        # silently deducting them the way net_profit does.
        operating_profit = (
            totals.revenue_accrual
            - totals.variable_expenses
            - totals.fixed_expenses
            - totals.payroll_accrual
        )
        classified_expenses = totals.variable_expenses + totals.fixed_expenses
        classification_rate = (
            classified_expenses / imported_expenses if imported_expenses else Decimal("0")
        )
        # Revora does not yet receive dedicated tax, bank-fee and depreciation
        # ledgers. Even a 100% category match therefore cannot certify net profit.
        # It genuinely can be certified once revenue has full-period 1C
        # coverage (an exact control total or complete calendar months) and
        # every expense is classified (nothing left in "uncategorized").
        revenue_coverage = totals.coverage.get("revenue_accrual")
        profit_is_complete = (
            is_full_coverage(revenue_coverage)
            and totals.uncategorized_expenses == 0
            and imported_expenses > 0
        )
        return PnlResponse(
            revenue_accrual=totals.revenue_accrual,
            revenue_payment=totals.revenue_payment,
            variable_expenses=totals.variable_expenses,
            fixed_expenses=totals.fixed_expenses,
            uncategorized_expenses=totals.uncategorized_expenses,
            payroll_accrual=totals.payroll_accrual,
            payroll_paid=totals.payroll_paid,
            operating_expenses=totals.operating_expenses,
            refunds=totals.refunds,
            insurance_payments=totals.insurance_payments,
            total_expenses=total_expenses,
            gross_profit=gross_profit,
            operating_profit=operating_profit,
            ebitda=operating_profit,
            net_profit=net_profit,
            expense_classification_rate=classification_rate,
            profit_is_complete=profit_is_complete,
            profit_label=(
                "Чистая прибыль"
                if profit_is_complete
                else "Операционная прибыль по доступным данным"
            ),
            meta=AnalyticsMeta(
                date_from=date_from,
                date_to=date_to,
                branch_id=branch_id,
                data_as_of=totals.data_as_of,
                official_metric_codes=sorted(totals.official_metrics),
                is_reconciled=bool(totals.official_metrics),
                coverage=_coverage_response(totals),
            ),
        )

    async def cashflow(
        self, user: User, date_from: date, date_to: date, branch_id: UUID | None
    ) -> CashFlowResponse:
        self._validate(user, date_from, date_to, branch_id)
        totals = await self.repository.cashflow_totals(
            user.tenant_id, date_from, date_to, branch_id
        )
        return CashFlowResponse(
            ledger=totals.ledger,
            inflow=totals.inflow,
            outflow=totals.outflow,
            net_cash_flow=totals.inflow - totals.outflow,
            closing_balance=totals.closing_balance,
            cashflow_is_complete=totals.cashflow_is_complete,
            meta=AnalyticsMeta(
                date_from=date_from,
                date_to=date_to,
                branch_id=branch_id,
                data_as_of=totals.data_as_of,
                official_metric_codes=sorted(totals.official_metrics),
                is_reconciled=bool(totals.official_metrics),
                coverage=_coverage_response(totals),
            ),
        )

    async def summary(
        self, user: User, date_from: date, date_to: date, branch_id: UUID | None
    ) -> FinanceSummaryResponse:
        pnl = await self.pnl(user, date_from, date_to, branch_id)
        cashflow = await self.cashflow(user, date_from, date_to, branch_id)
        timestamps = [item for item in (pnl.meta.data_as_of, cashflow.meta.data_as_of) if item]
        return FinanceSummaryResponse(
            revenue_accrual=pnl.revenue_accrual,
            revenue_payment=pnl.revenue_payment,
            total_expenses=pnl.total_expenses,
            net_profit=pnl.net_profit,
            net_cash_flow=cashflow.net_cash_flow,
            closing_balance=cashflow.closing_balance,
            cashflow_is_complete=cashflow.cashflow_is_complete,
            meta=AnalyticsMeta(
                date_from=date_from,
                date_to=date_to,
                branch_id=branch_id,
                data_as_of=max(timestamps) if timestamps else None,
                official_metric_codes=sorted(
                    set(pnl.meta.official_metric_codes) | set(cashflow.meta.official_metric_codes)
                ),
                is_reconciled=pnl.meta.is_reconciled or cashflow.meta.is_reconciled,
                coverage={**pnl.meta.coverage, **cashflow.meta.coverage},
            ),
        )

    @staticmethod
    def _validate(user: User, date_from: date, date_to: date, branch_id: UUID | None) -> None:
        if user.role not in {UserRole.OWNER, UserRole.MANAGER}:
            raise AppError("FORBIDDEN", "Financial analytics are not available for this role", 403)
        if date_from > date_to:
            raise AppError("INVALID_DATE_RANGE", "date_from must not be after date_to", 422)
        if (date_to - date_from).days > 1095:
            raise AppError("DATE_RANGE_TOO_LARGE", "Date range cannot exceed three years", 422)
        if branch_id is not None and user.branch_links:
            allowed = {link.branch_id for link in user.branch_links}
            if branch_id not in allowed:
                raise AppError("BRANCH_FORBIDDEN", "Branch is outside your access scope", 403)
