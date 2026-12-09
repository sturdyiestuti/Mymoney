"""User-scoped reports, chart series, and budget estimates."""

import calendar
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models import (
    Budget,
    Loan,
    LoanRepayment,
    PeopleLedgerEntry,
    Person,
    Received,
    SavingsEntry,
    Spending,
    User,
)
from backend.app.schemas.analytics import (
    BudgetPrediction,
    CategoryPattern,
    FinancialReport,
    BiggestSpending,
    LoanBalance,
    LoansReport,
    PeopleReport,
    PersonReport,
    PredictionBudget,
    PredictionLimitCheck,
    ReceivedReport,
    ReportCategory,
    SavingsReport,
    SpendingReport,
    TrendBucket,
    ChartSeries,
    SpendingCharts,
)
from backend.app.services.planning import list_budgets

MAX_CUSTOM_REPORT_DAYS = 3660
PREDICTION_HISTORY_DAYS = 56
PREDICTION_ASSUMPTIONS = [
    "The estimate assumes recent daily spending continues at a similar rate.",
    "It does not predict future income, savings transfers, or unrecorded transactions.",
    "This is an estimate, not a guarantee or financial advice.",
]


async def _user_timezone(user_id: UUID, session: AsyncSession) -> str:
    value = await session.scalar(select(User.timezone).where(User.id == user_id))
    if value is None:
        raise HTTPException(status_code=404, detail="Account not found.")
    return value


def _week_start(day: date) -> date:
    return day - timedelta(days=(day.weekday() + 1) % 7)


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _period_range(period: str, offset: int, today: date) -> tuple[date, date]:
    if period == "week":
        start = _week_start(today) + timedelta(days=7 * offset)
        return start, start + timedelta(days=6)
    total_months = today.year * 12 + today.month - 1 + offset
    year, month_zero = divmod(total_months, 12)
    month = month_zero + 1
    start = date(year, month, 1)
    last_day = calendar.monthrange(year, month)[1]
    return start, date(year, month, last_day)


def _previous_range(start: date, end: date) -> tuple[date, date]:
    previous_end = start - timedelta(days=1)
    duration = (end - start).days + 1
    return previous_end - timedelta(days=duration - 1), previous_end


def _utc_boundaries(
    start: date,
    end: date,
    timezone_name: str,
) -> tuple[datetime, datetime]:
    zone = ZoneInfo(timezone_name)
    local_start = datetime.combine(start, time.min, tzinfo=zone)
    local_end = datetime.combine(end + timedelta(days=1), time.min, tzinfo=zone)
    return (
        local_start.astimezone(timezone.utc),
        local_end.astimezone(timezone.utc),
    )


def _savings_delta():
    return case(
        (SavingsEntry.kind == "deposit", SavingsEntry.amount),
        else_=-SavingsEntry.amount,
    )


async def _build_report(
    user_id: UUID,
    session: AsyncSession,
    *,
    period: str,
    offset: int | None,
    start: date,
    end: date,
) -> FinancialReport:
    timezone_name = await _user_timezone(user_id, session)
    today = datetime.now(ZoneInfo(timezone_name)).date()
    previous_start, previous_end = _previous_range(start, end)

    current_spending = list(
        await session.scalars(
            select(Spending)
            .where(
                Spending.user_id == user_id,
                Spending.date >= start,
                Spending.date <= end,
            )
            .order_by(Spending.date, Spending.id)
        )
    )
    previous_spending = list(
        await session.scalars(
            select(Spending).where(
                Spending.user_id == user_id,
                Spending.date >= previous_start,
                Spending.date <= previous_end,
            )
        )
    )
    current_by_category: Counter[str] = Counter()
    previous_by_category: Counter[str] = Counter()
    daily_amounts: Counter[date] = Counter()
    for entry in current_spending:
        current_by_category[entry.category] += entry.amount
        daily_amounts[entry.date] += entry.amount
    for entry in previous_spending:
        previous_by_category[entry.category] += entry.amount

    total_spending = sum(entry.amount for entry in current_spending)
    previous_total = sum(entry.amount for entry in previous_spending)
    category_names = set(current_by_category) | set(previous_by_category)
    categories = [
        ReportCategory(
            category=category,
            amount=current_by_category[category],
            previous=previous_by_category[category],
            diff=current_by_category[category] - previous_by_category[category],
            share=round(current_by_category[category] * 100 / total_spending)
            if total_spending
            else 0,
        )
        for category in category_names
        if current_by_category[category] or previous_by_category[category]
    ]
    categories.sort(key=lambda item: (-item.amount, item.category))

    last_day = min(end, today)
    days_counted = max(0, (last_day - start).days + 1)
    average_per_day = round(total_spending / days_counted) if days_counted else 0
    biggest_entry = max(
        current_spending,
        key=lambda entry: (entry.amount, entry.id),
        default=None,
    )
    biggest = (
        BiggestSpending(
            amount=biggest_entry.amount,
            category=biggest_entry.category,
            description=biggest_entry.description,
            date=biggest_entry.date,
        )
        if biggest_entry
        else None
    )

    daily_buckets: list[TrendBucket] = []
    weekly_amounts: Counter[date] = Counter()
    monthly_amounts: Counter[date] = Counter()
    day = start
    while day <= end:
        amount = daily_amounts[day]
        daily_buckets.append(TrendBucket(start=day, amount=amount))
        weekly_amounts[_week_start(day)] += amount
        monthly_amounts[_month_start(day)] += amount
        day += timedelta(days=1)
    weekly_buckets = [
        TrendBucket(start=week, amount=amount)
        for week, amount in sorted(weekly_amounts.items())
    ]
    monthly_buckets = [
        TrendBucket(start=month, amount=amount)
        for month, amount in sorted(monthly_amounts.items())
    ]

    insights: list[str] = []
    if total_spending == 0:
        insights.append("No spending records in this period.")
    else:
        top = categories[0]
        insights.append(
            f"Most spent on {top.category}: Rs {top.amount} "
            f"({top.share}% of spending)."
        )
        if previous_total == 0:
            insights.append("No spending records in the previous period to compare.")
        else:
            difference = total_spending - previous_total
            change_percent = round(abs(difference) * 100 / previous_total)
            if difference > 0:
                insights.append(
                    f"Spending is up by Rs {difference} ({change_percent}%) "
                    "vs the previous period."
                )
            elif difference < 0:
                insights.append(
                    f"Spending is down by Rs {abs(difference)} ({change_percent}%) "
                    "vs the previous period."
                )
            else:
                insights.append("Spending is the same as the previous period.")

    received_values = await session.execute(
        select(func.coalesce(func.sum(Received.amount), 0), func.count(Received.id))
        .where(
            Received.user_id == user_id,
            Received.date >= start,
            Received.date <= end,
        )
    )
    received_total, received_count = received_values.one()

    local_start, local_end = _utc_boundaries(start, end, timezone_name)
    people_rows = (
        await session.execute(
            select(
                Person.id,
                Person.name,
                func.coalesce(func.sum(PeopleLedgerEntry.amount), 0),
                func.count(PeopleLedgerEntry.id),
            )
            .join(
                PeopleLedgerEntry,
                and_(
                    PeopleLedgerEntry.user_id == Person.user_id,
                    PeopleLedgerEntry.person_id == Person.id,
                ),
            )
            .where(
                Person.user_id == user_id,
                PeopleLedgerEntry.user_id == user_id,
                PeopleLedgerEntry.created_at >= local_start,
                PeopleLedgerEntry.created_at < local_end,
            )
            .group_by(Person.id, Person.name)
            .order_by(Person.name, Person.id)
        )
    ).all()
    people = [
        PersonReport(person_id=row[0], person=row[1], net=row[2], entries=row[3])
        for row in people_rows
    ]

    savings_rows = list(
        await session.scalars(
            select(SavingsEntry).where(
                SavingsEntry.user_id == user_id,
                SavingsEntry.date >= start,
                SavingsEntry.date <= end,
            )
        )
    )
    opening_balance = await session.scalar(
        select(func.coalesce(func.sum(_savings_delta()), 0)).where(
            SavingsEntry.user_id == user_id,
            SavingsEntry.date < start,
        )
    )
    closing_balance = await session.scalar(
        select(func.coalesce(func.sum(_savings_delta()), 0)).where(
            SavingsEntry.user_id == user_id,
            SavingsEntry.date <= end,
        )
    )

    loan_rows = list(
        await session.scalars(
            select(Loan).where(
                Loan.user_id == user_id,
                Loan.date <= end,
            )
        )
    )
    loan_ids = [loan.id for loan in loan_rows]
    repaid_by_kind: Counter[str] = Counter()
    if loan_ids:
        repayment_rows = await session.execute(
            select(Loan.kind, func.coalesce(func.sum(LoanRepayment.amount), 0))
            .join(
                LoanRepayment,
                and_(
                    LoanRepayment.user_id == Loan.user_id,
                    LoanRepayment.loan_id == Loan.id,
                ),
            )
            .where(
                Loan.user_id == user_id,
                Loan.id.in_(loan_ids),
                LoanRepayment.date <= end,
            )
            .group_by(Loan.kind)
        )
        repaid_by_kind.update({kind: amount for kind, amount in repayment_rows})

    principals: Counter[str] = Counter()
    for loan in loan_rows:
        principals[loan.kind] += loan.amount
    borrowed_principal = principals["borrowed"]
    lent_principal = principals["lent"]
    borrowed_repaid = repaid_by_kind["borrowed"]
    lent_repaid = repaid_by_kind["lent"]

    return FinancialReport(
        period=period,
        offset=offset,
        start=start,
        end=end,
        insights=insights,
        spending=SpendingReport(
            total=total_spending,
            previous_total=previous_total,
            count=len(current_spending),
            average_per_day=average_per_day,
            biggest=biggest,
            categories=categories,
            daily_trend=daily_buckets,
            weekly_trend=weekly_buckets,
            monthly_trend=monthly_buckets,
        ),
        received=ReceivedReport(total=received_total or 0, count=received_count),
        people=PeopleReport(
            net=sum(item.net for item in people),
            entries=sum(item.entries for item in people),
            people=people,
        ),
        savings=SavingsReport(
            opening_balance=opening_balance or 0,
            closing_balance=closing_balance or 0,
            deposits=sum(
                entry.amount for entry in savings_rows if entry.kind == "deposit"
            ),
            withdrawals=sum(
                entry.amount for entry in savings_rows if entry.kind == "withdrawal"
            ),
            budget_transfers=sum(
                entry.amount
                for entry in savings_rows
                if entry.kind == "budget_transfer"
            ),
            entries=len(savings_rows),
        ),
        loans=LoansReport(
            borrowed=LoanBalance(
                principal=borrowed_principal,
                repaid=borrowed_repaid,
                outstanding=borrowed_principal - borrowed_repaid,
            ),
            lent=LoanBalance(
                principal=lent_principal,
                repaid=lent_repaid,
                outstanding=lent_principal - lent_repaid,
            ),
        ),
    )


async def get_period_report(
    user_id: UUID,
    session: AsyncSession,
    *,
    period: str,
    offset: int,
) -> FinancialReport:
    timezone_name = await _user_timezone(user_id, session)
    today = datetime.now(ZoneInfo(timezone_name)).date()
    start, end = _period_range(period, offset, today)
    return await _build_report(
        user_id,
        session,
        period=period,
        offset=offset,
        start=start,
        end=end,
    )


async def get_custom_report(
    user_id: UUID,
    session: AsyncSession,
    *,
    start: date,
    end: date,
) -> FinancialReport:
    if end < start:
        raise HTTPException(
            status_code=422,
            detail="End date must be on or after the start date.",
        )
    if (end - start).days > MAX_CUSTOM_REPORT_DAYS:
        raise HTTPException(
            status_code=422,
            detail="Please choose a range of 10 years or less.",
        )
    return await _build_report(
        user_id,
        session,
        period="custom",
        offset=None,
        start=start,
        end=end,
    )


async def get_spending_charts(
    user_id: UUID,
    session: AsyncSession,
    *,
    start: date | None,
    end: date | None,
) -> SpendingCharts:
    if start is None and end is None:
        timezone_name = await _user_timezone(user_id, session)
        today = datetime.now(ZoneInfo(timezone_name)).date()
        first_date = await session.scalar(
            select(func.min(Spending.date)).where(Spending.user_id == user_id)
        )
        start = first_date or today
        end = today
    elif start is None or end is None:
        raise HTTPException(
            status_code=422,
            detail="Choose both report dates.",
        )

    report = await get_custom_report(
        user_id,
        session,
        start=start,
        end=end,
    )
    budget_list = await list_budgets(user_id, session)
    overlapping_budgets = [
        budget
        for budget in budget_list.budgets
        if budget.start_date <= end and budget.end_date >= start
    ]
    return SpendingCharts(
        start=start,
        end=end,
        categories=report.spending.categories,
        category_total=report.spending.total,
        totals={"spending": report.spending.total},
        series={
            "spending": ChartSeries(
                weekly=report.spending.weekly_trend,
                monthly=report.spending.monthly_trend,
            )
        },
        budgets=overlapping_budgets,
    )


def _prediction_state(budget: Budget, today: date) -> str:
    if budget.end_date < today:
        return "ended"
    if budget.start_date > today:
        return "upcoming"
    return "running"


async def get_budget_prediction(
    user_id: UUID,
    budget_id: int,
    session: AsyncSession,
) -> BudgetPrediction:
    timezone_name = await _user_timezone(user_id, session)
    today = datetime.now(ZoneInfo(timezone_name)).date()
    budget = await session.scalar(
        select(Budget).where(
            Budget.id == budget_id,
            Budget.user_id == user_id,
        )
    )
    if budget is None:
        raise HTTPException(status_code=404, detail="Budget not found.")

    spent = await session.scalar(
        select(func.coalesce(func.sum(Spending.amount), 0)).where(
            Spending.user_id == user_id,
            Spending.date >= budget.start_date,
            Spending.date <= budget.end_date,
        )
    )
    spent = int(spent or 0)
    remaining = budget.limit_amount - spent
    days_left = max(0, (budget.end_date - today).days)
    remaining_start = max(budget.start_date, today + timedelta(days=1))
    remaining_days = max(0, (budget.end_date - remaining_start).days + 1)
    daily_available = (
        round(max(remaining, 0) / remaining_days) if remaining_days else 0
    )
    prediction_budget = PredictionBudget(
        id=budget.id,
        name=budget.name,
        limit=budget.limit_amount,
        start_date=budget.start_date,
        end_date=budget.end_date,
        spent=spent,
    )
    state = _prediction_state(budget, today)
    first_spending = await session.scalar(
        select(func.min(Spending.date)).where(Spending.user_id == user_id)
    )
    if first_spending is None:
        return BudgetPrediction(
            enough_data=False,
            reason="no_spending_history",
            state=state,
            budget=prediction_budget,
            confidence=None,
            history_days=0,
            days_left=days_left,
            average_daily_spending=0,
            weekly_spending=0,
            next_week=0,
            estimated_remaining_budget=remaining,
            daily_amount_available_until_end=daily_available,
            limit_check=None,
            overall=None,
            summary="There is not enough spending history to estimate this budget yet.",
            category_patterns=[],
            suggestions=[],
            assumptions=PREDICTION_ASSUMPTIONS,
        )

    recent_start = max(first_spending, today - timedelta(days=PREDICTION_HISTORY_DAYS - 1))
    history_days = max(1, (today - recent_start).days + 1)
    recent_rows = list(
        await session.scalars(
            select(Spending).where(
                Spending.user_id == user_id,
                Spending.date >= recent_start,
                Spending.date <= today,
            )
        )
    )
    recent_total = sum(entry.amount for entry in recent_rows)
    if recent_total == 0:
        return BudgetPrediction(
            enough_data=False,
            reason="no_recent_spending",
            state=state,
            budget=prediction_budget,
            confidence=None,
            history_days=history_days,
            days_left=days_left,
            average_daily_spending=0,
            weekly_spending=0,
            next_week=0,
            estimated_remaining_budget=remaining,
            daily_amount_available_until_end=daily_available,
            limit_check=None,
            overall=None,
            summary="There is no recent spending to use for a reliable estimate.",
            category_patterns=[],
            suggestions=[],
            assumptions=PREDICTION_ASSUMPTIONS,
        )

    if state == "ended" and remaining_days == 0:
        return BudgetPrediction(
            enough_data=True,
            reason=None,
            state="ended",
            budget=prediction_budget,
            confidence="Low" if history_days < 14 else "Medium" if history_days < 28 else "High",
            history_days=history_days,
            days_left=days_left,
            average_daily_spending=round(recent_total / history_days),
            weekly_spending=round(recent_total / history_days * 7),
            next_week=0,
            estimated_remaining_budget=remaining,
            daily_amount_available_until_end=0,
            limit_check=None,
            overall=None,
            summary="This budget has ended, so there is nothing left to predict.",
            category_patterns=[],
            suggestions=[],
            assumptions=PREDICTION_ASSUMPTIONS,
        )

    average_daily = recent_total / history_days
    weekly_spending = round(average_daily * 7)
    expected_spending = round(average_daily * remaining_days)
    if expected_spending > remaining:
        status = "Likely to exceed"
    elif remaining > 0 and expected_spending * 5 >= remaining * 4:
        status = "Warning"
    else:
        status = "Safe"
    check = PredictionLimitCheck(
        status=status,
        room=remaining,
        expected=expected_spending,
    )

    category_amounts: Counter[str] = Counter()
    for entry in recent_rows:
        category_amounts[entry.category] += entry.amount
    category_total = sum(category_amounts.values())
    category_patterns = [
        CategoryPattern(
            category=category,
            amount=amount,
            weekly_estimate=round(amount / history_days * 7),
            share=round(amount * 100 / category_total),
        )
        for category, amount in sorted(
            category_amounts.items(),
            key=lambda item: (-item[1], item[0]),
        )[:3]
    ]

    summary = (
        f"Recent spending suggests the budget may remain within its limit "
        f"through {budget.end_date}."
        if status == "Safe"
        else f"If recent spending continues, this budget may exceed its limit "
        f"before {budget.end_date}."
    )
    suggestions: list[str] = []
    if status != "Safe":
        excess = expected_spending - max(remaining, 0)
        if remaining_days and excess > 0:
            weekly_reduction = round(excess * 7 / remaining_days)
            suggestions.append(
                f"To meet the current estimate, spending would need to fall by "
                f"about Rs {weekly_reduction} per week."
            )
        if category_patterns:
            for pattern in category_patterns:
                suggestions.append(
                    f"{pattern.category}: about Rs {pattern.weekly_estimate}/week "
                    f"({pattern.share}% of recent spending)."
                )

    return BudgetPrediction(
        enough_data=True,
        reason=None,
        state=state,
        budget=prediction_budget,
        confidence="Low" if history_days < 14 else "Medium" if history_days < 28 else "High",
        history_days=history_days,
        days_left=days_left,
        average_daily_spending=round(average_daily),
        weekly_spending=weekly_spending,
        next_week=round(average_daily * min(7, days_left)),
        estimated_remaining_budget=remaining,
        daily_amount_available_until_end=daily_available,
        limit_check=check,
        overall=status,
        summary=summary,
        category_patterns=category_patterns,
        suggestions=suggestions,
        assumptions=PREDICTION_ASSUMPTIONS,
    )
