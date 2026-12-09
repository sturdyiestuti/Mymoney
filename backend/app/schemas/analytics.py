"""Chart-friendly report and budget-prediction response schemas."""

from datetime import date
from typing import Literal

from backend.app.schemas.finance import FinanceInput
from backend.app.schemas.planning import BudgetResponse

ReportPeriod = Literal["week", "month", "custom"]
PredictionState = Literal["upcoming", "running", "ended"]
PredictionStatus = Literal["Safe", "Warning", "Likely to exceed"]


class TrendBucket(FinanceInput):
    start: date
    amount: int


class ReportCategory(FinanceInput):
    category: str
    amount: int
    previous: int
    diff: int
    share: int


class BiggestSpending(FinanceInput):
    amount: int
    category: str
    description: str
    date: date


class SpendingReport(FinanceInput):
    total: int
    previous_total: int
    count: int
    average_per_day: int
    biggest: BiggestSpending | None
    categories: list[ReportCategory]
    daily_trend: list[TrendBucket]
    weekly_trend: list[TrendBucket]
    monthly_trend: list[TrendBucket]


class ReceivedReport(FinanceInput):
    total: int
    count: int


class PersonReport(FinanceInput):
    person_id: int
    person: str
    net: int
    entries: int


class PeopleReport(FinanceInput):
    net: int
    entries: int
    people: list[PersonReport]


class SavingsReport(FinanceInput):
    opening_balance: int
    closing_balance: int
    deposits: int
    withdrawals: int
    budget_transfers: int
    entries: int


class LoanBalance(FinanceInput):
    principal: int
    repaid: int
    outstanding: int


class LoansReport(FinanceInput):
    borrowed: LoanBalance
    lent: LoanBalance


class FinancialReport(FinanceInput):
    period: ReportPeriod
    offset: int | None
    start: date
    end: date
    insights: list[str]
    spending: SpendingReport
    received: ReceivedReport
    people: PeopleReport
    savings: SavingsReport
    loans: LoansReport


class ChartSeries(FinanceInput):
    weekly: list[TrendBucket]
    monthly: list[TrendBucket]


class SpendingCharts(FinanceInput):
    start: date
    end: date
    categories: list[ReportCategory]
    category_total: int
    totals: dict[str, int]
    series: dict[str, ChartSeries]
    budgets: list[BudgetResponse]


class PredictionBudget(FinanceInput):
    id: int
    name: str
    limit: int
    start_date: date
    end_date: date
    spent: int


class PredictionLimitCheck(FinanceInput):
    status: PredictionStatus
    room: int
    expected: int


class CategoryPattern(FinanceInput):
    category: str
    amount: int
    weekly_estimate: int
    share: int


class BudgetPrediction(FinanceInput):
    enough_data: bool
    reason: str | None
    state: PredictionState
    budget: PredictionBudget
    confidence: Literal["Low", "Medium", "High"] | None
    history_days: int
    days_left: int
    average_daily_spending: int
    weekly_spending: int
    next_week: int
    estimated_remaining_budget: int
    daily_amount_available_until_end: int
    limit_check: PredictionLimitCheck | None
    overall: PredictionStatus | None
    summary: str
    category_patterns: list[CategoryPattern]
    suggestions: list[str]
    assumptions: list[str]
