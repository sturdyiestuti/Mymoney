"""Authenticated reports and budget-prediction endpoints."""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.auth import get_current_user
from backend.app.core.database import get_db
from backend.app.schemas.analytics import (
    BudgetPrediction,
    FinancialReport,
    SpendingCharts,
)
from backend.app.schemas.auth import UserSafeDetails
from backend.app.services.analytics import (
    get_budget_prediction,
    get_custom_report,
    get_period_report,
    get_spending_charts,
)

router = APIRouter(tags=["reports and predictions"])
BudgetId = Annotated[int, Path(gt=0)]
ReportOffset = Annotated[int, Query(ge=-600, le=0)]


@router.get("/api/reports", response_model=FinancialReport)
async def read_period_report(
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    period: Literal["week", "month"] = Query(default="week"),
    offset: ReportOffset = 0,
) -> FinancialReport:
    response.headers["Cache-Control"] = "no-store"
    return await get_period_report(
        current_user.user_id,
        session,
        period=period,
        offset=offset,
    )


@router.get("/api/reports/custom", response_model=FinancialReport)
async def read_custom_report(
    response: Response,
    start: date,
    end: date,
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> FinancialReport:
    response.headers["Cache-Control"] = "no-store"
    return await get_custom_report(
        current_user.user_id,
        session,
        start=start,
        end=end,
    )


@router.get(
    "/api/predictions/{budget_id}",
    response_model=BudgetPrediction,
)
async def read_budget_prediction(
    budget_id: BudgetId,
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> BudgetPrediction:
    response.headers["Cache-Control"] = "no-store"
    return await get_budget_prediction(
        current_user.user_id,
        budget_id,
        session,
    )


@router.get("/api/charts", response_model=SpendingCharts)
async def read_spending_charts(
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    start: date | None = None,
    end: date | None = None,
) -> SpendingCharts:
    response.headers["Cache-Control"] = "no-store"
    return await get_spending_charts(
        current_user.user_id,
        session,
        start=start,
        end=end,
    )
