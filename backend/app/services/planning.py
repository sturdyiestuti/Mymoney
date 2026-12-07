"""Tenant-scoped budget, savings, and loan operations."""

from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models import (
    Budget,
    Loan,
    LoanRepayment,
    SavingsEntry,
    Spending,
    User,
)
from backend.app.schemas.planning import (
    BudgetListResponse,
    BudgetResponse,
    LoanGroupResponse,
    LoanListResponse,
    LoanRepaymentHistory,
    LoanRepaymentResponse,
    LoanResponse,
    SavingsEntryResponse,
    SavingsListResponse,
    SavingsTransferResponse,
)

MAX_SAVINGS_TRANSFERRED_BUDGET = 999_999_999


async def _lock_user(user_id: UUID, session: AsyncSession) -> str:
    user = await session.scalar(
        select(User).where(User.id == user_id).with_for_update()
    )
    if user is None:
        raise HTTPException(status_code=404, detail="Account not found.")
    return user.timezone


async def _savings_balance(user_id: UUID, session: AsyncSession) -> int:
    balance = await session.scalar(
        select(
            func.coalesce(
                func.sum(
                    case(
                        (SavingsEntry.kind == "deposit", SavingsEntry.amount),
                        else_=-SavingsEntry.amount,
                    )
                ),
                0,
            )
        ).where(SavingsEntry.user_id == user_id)
    )
    return balance or 0


async def list_budgets(
    user_id: UUID,
    session: AsyncSession,
) -> BudgetListResponse:
    timezone_name = await session.scalar(
        select(User.timezone).where(User.id == user_id)
    )
    if timezone_name is None:
        raise HTTPException(status_code=404, detail="Account not found.")
    today = datetime.now(ZoneInfo(timezone_name)).date()
    rows = (
        await session.execute(
            select(
                Budget,
                func.coalesce(func.sum(Spending.amount), 0).label("spent"),
            )
            .outerjoin(
                Spending,
                and_(
                    Spending.user_id == user_id,
                    Spending.date >= Budget.start_date,
                    Spending.date <= Budget.end_date,
                ),
            )
            .where(Budget.user_id == user_id)
            .group_by(Budget.id)
            .order_by(Budget.end_date, Budget.id)
        )
    ).all()
    summaries = []
    for budget, spent in rows:
        if budget.start_date > today:
            status = "upcoming"
        elif budget.end_date < today:
            status = "ended"
        else:
            status = "active"
        summaries.append(
            (
                {"active": 0, "upcoming": 1, "ended": 2}[status],
                budget.end_date,
                budget.id,
                BudgetResponse(
                    id=budget.id,
                    name=budget.name,
                    limit=budget.limit_amount,
                    start_date=budget.start_date,
                    end_date=budget.end_date,
                    spent=spent,
                    remaining=budget.limit_amount - spent,
                    percent=round(spent * 100 / budget.limit_amount),
                    status=status,
                ),
            )
        )
    summaries.sort(key=lambda item: item[:3])
    return BudgetListResponse(budgets=[item[3] for item in summaries])


async def create_budget(
    user_id: UUID,
    name: str,
    limit_amount: int,
    start_date: date,
    end_date: date,
    session: AsyncSession,
) -> BudgetListResponse:
    async with session.begin():
        session.add(
            Budget(
                user_id=user_id,
                name=name,
                limit_amount=limit_amount,
                start_date=start_date,
                end_date=end_date,
            )
        )
    return await list_budgets(user_id, session)


async def _get_owned_budget(
    user_id: UUID,
    budget_id: int,
    session: AsyncSession,
    *,
    for_update: bool = False,
) -> Budget:
    statement = select(Budget).where(
        Budget.id == budget_id,
        Budget.user_id == user_id,
    )
    if for_update:
        statement = statement.with_for_update()
    budget = await session.scalar(statement)
    if budget is None:
        raise HTTPException(status_code=404, detail="Budget not found.")
    return budget


async def update_budget(
    user_id: UUID,
    budget_id: int,
    name: str,
    limit_amount: int,
    start_date: date,
    end_date: date,
    session: AsyncSession,
) -> BudgetListResponse:
    async with session.begin():
        budget = await _get_owned_budget(
            user_id,
            budget_id,
            session,
            for_update=True,
        )
        budget.name = name
        budget.limit_amount = limit_amount
        budget.start_date = start_date
        budget.end_date = end_date
    return await list_budgets(user_id, session)


async def delete_budget(
    user_id: UUID,
    budget_id: int,
    session: AsyncSession,
) -> BudgetListResponse:
    async with session.begin():
        budget = await _get_owned_budget(
            user_id,
            budget_id,
            session,
            for_update=True,
        )
        has_transfer = await session.scalar(
            select(SavingsEntry.id)
            .where(
                SavingsEntry.user_id == user_id,
                SavingsEntry.budget_id == budget_id,
                SavingsEntry.kind == "budget_transfer",
            )
            .limit(1)
        )
        if has_transfer is not None:
            raise HTTPException(
                status_code=409,
                detail="This budget has Savings transfers and cannot be deleted.",
            )
        await session.delete(budget)
    return await list_budgets(user_id, session)


async def list_savings(
    user_id: UUID,
    session: AsyncSession,
) -> SavingsListResponse:
    entries = list(
        await session.scalars(
            select(SavingsEntry)
            .where(SavingsEntry.user_id == user_id)
            .order_by(SavingsEntry.date.desc(), SavingsEntry.id.desc())
        )
    )
    return SavingsListResponse(
        balance=await _savings_balance(user_id, session),
        entries=[
            SavingsEntryResponse(
                id=entry.id,
                kind=entry.kind,
                amount=entry.amount,
                date=entry.date,
                description=entry.description,
                budget_id=entry.budget_id,
                budget_name=entry.budget_name,
            )
            for entry in entries
        ],
    )


async def create_savings_entry(
    user_id: UUID,
    kind: str,
    amount: int,
    entry_date: date,
    description: str,
    session: AsyncSession,
) -> SavingsListResponse:
    async with session.begin():
        await _lock_user(user_id, session)
        balance = await _savings_balance(user_id, session)
        if kind == "withdrawal" and amount > balance:
            raise HTTPException(
                status_code=409,
                detail="The withdrawal is greater than your available Savings balance.",
            )
        session.add(
            SavingsEntry(
                user_id=user_id,
                kind=kind,
                amount=amount,
                date=entry_date,
                description=description.strip(),
            )
        )
    return await list_savings(user_id, session)


async def update_savings_entry(
    user_id: UUID,
    entry_id: int,
    kind: str,
    amount: int,
    entry_date: date,
    description: str,
    session: AsyncSession,
) -> SavingsListResponse:
    async with session.begin():
        await _lock_user(user_id, session)
        entry = await session.scalar(
            select(SavingsEntry)
            .where(SavingsEntry.id == entry_id, SavingsEntry.user_id == user_id)
            .with_for_update()
        )
        if entry is None:
            raise HTTPException(status_code=404, detail="Savings record not found.")
        if entry.kind == "budget_transfer":
            raise HTTPException(
                status_code=409,
                detail="Budget transfers cannot be edited.",
            )
        balance = await _savings_balance(user_id, session)
        old_delta = entry.amount if entry.kind == "deposit" else -entry.amount
        new_delta = amount if kind == "deposit" else -amount
        if balance - old_delta + new_delta < 0:
            raise HTTPException(
                status_code=409,
                detail="This change would make the Savings balance negative.",
            )
        entry.kind = kind
        entry.amount = amount
        entry.date = entry_date
        entry.description = description.strip()
    return await list_savings(user_id, session)


async def delete_savings_entry(
    user_id: UUID,
    entry_id: int,
    session: AsyncSession,
) -> SavingsListResponse:
    async with session.begin():
        await _lock_user(user_id, session)
        entry = await session.scalar(
            select(SavingsEntry)
            .where(SavingsEntry.id == entry_id, SavingsEntry.user_id == user_id)
            .with_for_update()
        )
        if entry is None:
            raise HTTPException(status_code=404, detail="Savings record not found.")
        if entry.kind == "budget_transfer":
            raise HTTPException(
                status_code=409,
                detail="Budget transfers are permanent history and cannot be deleted.",
            )
        balance = await _savings_balance(user_id, session)
        delta = entry.amount if entry.kind == "deposit" else -entry.amount
        if balance - delta < 0:
            raise HTTPException(
                status_code=409,
                detail="This deposit has already been used by a budget transfer.",
            )
        await session.delete(entry)
    return await list_savings(user_id, session)


async def transfer_savings_to_budget(
    user_id: UUID,
    amount: int,
    budget_id: int,
    entry_date: date,
    description: str,
    session: AsyncSession,
) -> SavingsTransferResponse:
    async with session.begin():
        timezone_name = await _lock_user(user_id, session)
        budget = await _get_owned_budget(
            user_id,
            budget_id,
            session,
            for_update=True,
        )
        today = datetime.now(ZoneInfo(timezone_name)).date()
        if not budget.start_date <= today <= budget.end_date:
            raise HTTPException(
                status_code=422,
                detail="Savings can only be transferred to an active budget.",
            )
        if budget.limit_amount + amount > MAX_SAVINGS_TRANSFERRED_BUDGET:
            raise HTTPException(
                status_code=422,
                detail="The resulting budget limit cannot exceed Rs 999,999,999.",
            )
        balance = await _savings_balance(user_id, session)
        if amount > balance:
            raise HTTPException(
                status_code=422,
                detail="The transfer is greater than your available Savings balance.",
            )
        budget_name = budget.name
        budget.limit_amount += amount
        session.add(
            SavingsEntry(
                user_id=user_id,
                kind="budget_transfer",
                amount=amount,
                date=entry_date,
                description=description.strip()
                or f"Transferred to budget {budget_name}",
                budget_id=budget_id,
                budget_name=budget_name,
            )
        )
    return SavingsTransferResponse(
        savings=await list_savings(user_id, session),
        budgets=await list_budgets(user_id, session),
    )


def _repayment_response(repayment: LoanRepayment) -> LoanRepaymentResponse:
    return LoanRepaymentResponse(
        id=repayment.id,
        loan_id=repayment.loan_id,
        amount=repayment.amount,
        date=repayment.date,
        description=repayment.description,
    )


async def list_loans(
    user_id: UUID,
    session: AsyncSession,
) -> LoanListResponse:
    loans = list(
        await session.scalars(
            select(Loan)
            .where(Loan.user_id == user_id)
            .order_by(Loan.date.desc(), Loan.id.desc())
        )
    )
    loan_ids = [loan.id for loan in loans]
    repayments_by_loan: dict[int, list[LoanRepaymentResponse]] = {
        loan_id: [] for loan_id in loan_ids
    }
    if loan_ids:
        repayments = await session.scalars(
            select(LoanRepayment)
            .where(
                LoanRepayment.user_id == user_id,
                LoanRepayment.loan_id.in_(loan_ids),
            )
            .order_by(LoanRepayment.date.desc(), LoanRepayment.id.desc())
        )
        for repayment in repayments:
            repayments_by_loan[repayment.loan_id].append(
                _repayment_response(repayment)
            )

    responses = []
    for loan in loans:
        repayments = repayments_by_loan[loan.id]
        repaid = sum(repayment.amount for repayment in repayments)
        responses.append(
            LoanResponse(
                id=loan.id,
                kind=loan.kind,
                lender=loan.lender,
                amount=loan.amount,
                date=loan.date,
                description=loan.description,
                repayments=repayments,
                repaid=repaid,
                outstanding=loan.amount - repaid,
            )
        )

    borrowed = [loan for loan in responses if loan.kind == "borrowed"]
    lent = [loan for loan in responses if loan.kind == "lent"]
    borrowed_repaid = sum(loan.repaid for loan in borrowed)
    lent_repaid = sum(loan.repaid for loan in lent)
    borrowed_outstanding = sum(loan.outstanding for loan in borrowed)
    lent_outstanding = sum(loan.outstanding for loan in lent)
    return LoanListResponse(
        borrowed=LoanGroupResponse(
            total_borrowed=sum(loan.amount for loan in borrowed),
            total_repaid=borrowed_repaid,
            outstanding=borrowed_outstanding,
            loans=borrowed,
        ),
        lent=LoanGroupResponse(
            total_lent=sum(loan.amount for loan in lent),
            total_returned=lent_repaid,
            outstanding=lent_outstanding,
            loans=lent,
        ),
        total_borrowed=sum(loan.amount for loan in borrowed),
        total_repaid=borrowed_repaid,
        outstanding=borrowed_outstanding,
        loans=responses,
    )


async def _get_owned_loan(
    user_id: UUID,
    loan_id: int,
    session: AsyncSession,
    *,
    for_update: bool = False,
) -> Loan:
    statement = select(Loan).where(
        Loan.id == loan_id,
        Loan.user_id == user_id,
    )
    if for_update:
        statement = statement.with_for_update()
    loan = await session.scalar(statement)
    if loan is None:
        raise HTTPException(status_code=404, detail="Loan not found.")
    return loan


async def create_loan(
    user_id: UUID,
    kind: str,
    lender: str,
    amount: int,
    entry_date: date,
    description: str,
    session: AsyncSession,
) -> LoanListResponse:
    async with session.begin():
        session.add(
            Loan(
                user_id=user_id,
                kind=kind,
                lender=lender,
                amount=amount,
                date=entry_date,
                description=description.strip(),
            )
        )
    return await list_loans(user_id, session)


async def update_loan(
    user_id: UUID,
    loan_id: int,
    kind: str,
    lender: str,
    amount: int,
    entry_date: date,
    description: str,
    session: AsyncSession,
) -> LoanListResponse:
    async with session.begin():
        loan = await _get_owned_loan(user_id, loan_id, session, for_update=True)
        if loan.kind != kind:
            raise HTTPException(
                status_code=422,
                detail="A loan's direction cannot be changed while editing it.",
            )
        repaid = await session.scalar(
            select(func.coalesce(func.sum(LoanRepayment.amount), 0)).where(
                LoanRepayment.user_id == user_id,
                LoanRepayment.loan_id == loan_id,
            )
        )
        if amount < repaid:
            payment_type = "returns" if loan.kind == "lent" else "repayments"
            raise HTTPException(
                status_code=422,
                detail=f"The amount cannot be less than {payment_type} already recorded.",
            )
        loan.lender = lender
        loan.amount = amount
        loan.date = entry_date
        loan.description = description.strip()
    return await list_loans(user_id, session)


async def delete_loan(
    user_id: UUID,
    loan_id: int,
    session: AsyncSession,
) -> LoanListResponse:
    async with session.begin():
        loan = await _get_owned_loan(user_id, loan_id, session, for_update=True)
        has_repayment = await session.scalar(
            select(LoanRepayment.id)
            .where(
                LoanRepayment.user_id == user_id,
                LoanRepayment.loan_id == loan_id,
            )
            .limit(1)
        )
        if has_repayment is not None:
            raise HTTPException(
                status_code=409,
                detail="This loan has repayment history. Remove its repayments first if needed.",
            )
        await session.delete(loan)
    return await list_loans(user_id, session)


async def list_loan_repayments(
    user_id: UUID,
    loan_id: int,
    session: AsyncSession,
) -> LoanRepaymentHistory:
    await _get_owned_loan(user_id, loan_id, session)
    repayments = await session.scalars(
        select(LoanRepayment)
        .where(
            LoanRepayment.user_id == user_id,
            LoanRepayment.loan_id == loan_id,
        )
        .order_by(LoanRepayment.date.desc(), LoanRepayment.id.desc())
    )
    return LoanRepaymentHistory(
        loan_id=loan_id,
        repayments=[_repayment_response(repayment) for repayment in repayments],
    )


async def create_loan_repayment(
    user_id: UUID,
    loan_id: int,
    amount: int,
    entry_date: date,
    description: str,
    session: AsyncSession,
) -> LoanListResponse:
    async with session.begin():
        loan = await _get_owned_loan(user_id, loan_id, session, for_update=True)
        repaid = await session.scalar(
            select(func.coalesce(func.sum(LoanRepayment.amount), 0)).where(
                LoanRepayment.user_id == user_id,
                LoanRepayment.loan_id == loan_id,
            )
        )
        if amount > loan.amount - repaid:
            action = "return" if loan.kind == "lent" else "repayment"
            raise HTTPException(
                status_code=422,
                detail=f"The {action} is greater than the outstanding balance.",
            )
        session.add(
            LoanRepayment(
                user_id=user_id,
                loan_id=loan_id,
                amount=amount,
                date=entry_date,
                description=description.strip(),
            )
        )
    return await list_loans(user_id, session)


async def delete_loan_repayment(
    user_id: UUID,
    repayment_id: int,
    session: AsyncSession,
) -> LoanListResponse:
    async with session.begin():
        repayment = await session.scalar(
            select(LoanRepayment)
            .where(
                LoanRepayment.id == repayment_id,
                LoanRepayment.user_id == user_id,
            )
            .with_for_update()
        )
        if repayment is None:
            raise HTTPException(
                status_code=404,
                detail="Loan repayment not found.",
            )
        await _get_owned_loan(
            user_id,
            repayment.loan_id,
            session,
            for_update=True,
        )
        await session.delete(repayment)
    return await list_loans(user_id, session)
