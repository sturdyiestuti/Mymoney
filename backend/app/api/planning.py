"""Authenticated tenant-scoped budgets, savings, and loans."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.auth import get_current_user, require_csrf
from backend.app.core.database import get_db
from backend.app.schemas.auth import UserSafeDetails
from backend.app.schemas.planning import (
    BudgetInput,
    BudgetListResponse,
    LoanInput,
    LoanListResponse,
    LoanRepaymentHistory,
    LoanRepaymentInput,
    SavingsEntryInput,
    SavingsListResponse,
    SavingsTransferInput,
    SavingsTransferResponse,
)
from backend.app.services.planning import (
    create_budget,
    create_loan,
    create_loan_repayment,
    create_savings_entry,
    delete_budget,
    delete_loan,
    delete_loan_repayment,
    delete_savings_entry,
    list_budgets,
    list_loan_repayments,
    list_loans,
    list_savings,
    transfer_savings_to_budget,
    update_budget,
    update_loan,
    update_savings_entry,
)

router = APIRouter(tags=["budgets, savings, and loans"])
BudgetId = Annotated[int, Path(gt=0)]
SavingsEntryId = Annotated[int, Path(gt=0)]
LoanId = Annotated[int, Path(gt=0)]
RepaymentId = Annotated[int, Path(gt=0)]


@router.get("/api/budgets", response_model=BudgetListResponse)
async def read_budgets(
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> BudgetListResponse:
    return await list_budgets(current_user.user_id, session)


@router.post(
    "/api/budgets",
    response_model=BudgetListResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_budget(
    payload: BudgetInput,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> BudgetListResponse:
    return await create_budget(
        current_user.user_id,
        payload.name,
        payload.limit,
        payload.start_date,
        payload.end_date,
        session,
    )


@router.put("/api/budgets/{budget_id}", response_model=BudgetListResponse)
async def edit_budget(
    budget_id: BudgetId,
    payload: BudgetInput,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> BudgetListResponse:
    return await update_budget(
        current_user.user_id,
        budget_id,
        payload.name,
        payload.limit,
        payload.start_date,
        payload.end_date,
        session,
    )


@router.delete("/api/budgets/{budget_id}", response_model=BudgetListResponse)
async def remove_budget(
    budget_id: BudgetId,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> BudgetListResponse:
    return await delete_budget(current_user.user_id, budget_id, session)


@router.get("/api/savings", response_model=SavingsListResponse)
async def read_savings(
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> SavingsListResponse:
    return await list_savings(current_user.user_id, session)


@router.post(
    "/api/savings",
    response_model=SavingsListResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_savings_entry(
    payload: SavingsEntryInput,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> SavingsListResponse:
    return await create_savings_entry(
        current_user.user_id,
        payload.kind,
        payload.amount,
        payload.date,
        payload.description,
        session,
    )


@router.put(
    "/api/savings/{entry_id}",
    response_model=SavingsListResponse,
)
async def edit_savings_entry(
    entry_id: SavingsEntryId,
    payload: SavingsEntryInput,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> SavingsListResponse:
    return await update_savings_entry(
        current_user.user_id,
        entry_id,
        payload.kind,
        payload.amount,
        payload.date,
        payload.description,
        session,
    )


@router.delete(
    "/api/savings/{entry_id}",
    response_model=SavingsListResponse,
)
async def remove_savings_entry(
    entry_id: SavingsEntryId,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> SavingsListResponse:
    return await delete_savings_entry(current_user.user_id, entry_id, session)


@router.post(
    "/api/savings/transfers",
    response_model=SavingsTransferResponse,
    status_code=status.HTTP_201_CREATED,
)
async def transfer_savings(
    payload: SavingsTransferInput,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> SavingsTransferResponse:
    return await transfer_savings_to_budget(
        current_user.user_id,
        payload.amount,
        payload.budget_id,
        payload.date,
        payload.description,
        session,
    )


@router.get("/api/loans", response_model=LoanListResponse)
async def read_loans(
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> LoanListResponse:
    return await list_loans(current_user.user_id, session)


@router.post(
    "/api/loans",
    response_model=LoanListResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_loan(
    payload: LoanInput,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> LoanListResponse:
    return await create_loan(
        current_user.user_id,
        payload.kind,
        payload.lender,
        payload.amount,
        payload.date,
        payload.description,
        session,
    )


@router.put("/api/loans/{loan_id}", response_model=LoanListResponse)
async def edit_loan(
    loan_id: LoanId,
    payload: LoanInput,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> LoanListResponse:
    return await update_loan(
        current_user.user_id,
        loan_id,
        payload.kind,
        payload.lender,
        payload.amount,
        payload.date,
        payload.description,
        session,
    )


@router.delete("/api/loans/{loan_id}", response_model=LoanListResponse)
async def remove_loan(
    loan_id: LoanId,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> LoanListResponse:
    return await delete_loan(current_user.user_id, loan_id, session)


@router.get(
    "/api/loans/{loan_id}/repayments",
    response_model=LoanRepaymentHistory,
)
async def read_loan_repayments(
    loan_id: LoanId,
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> LoanRepaymentHistory:
    return await list_loan_repayments(current_user.user_id, loan_id, session)


@router.post(
    "/api/loans/{loan_id}/repayments",
    response_model=LoanListResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_loan_repayment(
    loan_id: LoanId,
    payload: LoanRepaymentInput,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> LoanListResponse:
    return await create_loan_repayment(
        current_user.user_id,
        loan_id,
        payload.amount,
        payload.date,
        payload.description,
        session,
    )


@router.delete(
    "/api/loans/repayments/{repayment_id}",
    response_model=LoanListResponse,
)
async def remove_loan_repayment(
    repayment_id: RepaymentId,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> LoanListResponse:
    return await delete_loan_repayment(
        current_user.user_id,
        repayment_id,
        session,
    )
