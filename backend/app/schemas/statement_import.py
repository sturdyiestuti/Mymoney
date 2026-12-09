"""Validated preview and confirmation payloads for PDF statement imports."""

from datetime import date
from typing import Literal

from pydantic import Field

from backend.app.schemas.finance import FinanceInput, SpendingCategory


class StatementTransactionPreview(FinanceInput):
    source_index: int = Field(..., ge=0)
    date: date | None
    description: str = Field(..., max_length=200)
    amount: int | None = Field(default=None, gt=0, le=999_999_999)
    category: SpendingCategory
    confidence: Literal["high", "medium", "low"]
    requires_review: bool


class StatementPreviewResponse(FinanceInput):
    statement_id: str = Field(..., pattern=r"^[0-9a-f]{64}\.[0-9a-f]{64}$")
    transactions: list[StatementTransactionPreview] = Field(..., max_length=500)
    warnings: list[str] = Field(..., max_length=100)


class StatementImportRow(FinanceInput):
    source_index: int = Field(..., ge=0)
    date: date
    description: str = Field(..., max_length=200)
    amount: int = Field(..., gt=0, le=999_999_999)
    category: SpendingCategory


class StatementImportRequest(FinanceInput):
    statement_id: str = Field(..., pattern=r"^[0-9a-f]{64}\.[0-9a-f]{64}$")
    transactions: list[StatementImportRow] = Field(..., min_length=1, max_length=500)


class StatementImportResponse(FinanceInput):
    imported: int
    duplicates_skipped: int
