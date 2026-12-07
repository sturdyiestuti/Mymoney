"""Request and response schemas for budgets, savings, and loans."""

from datetime import date
from typing import Literal

from pydantic import Field, field_validator, model_validator

from backend.app.schemas.finance import FinanceInput

BudgetStatus = Literal["active", "upcoming", "ended"]
SavingsKind = Literal["deposit", "withdrawal"]
LoanKind = Literal["borrowed", "lent"]


class BudgetInput(FinanceInput):
    name: str = Field(..., min_length=1, max_length=60)
    limit: int = Field(..., gt=0)
    start_date: date
    end_date: date

    @field_validator("name")
    @classmethod
    def nonblank_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Enter a budget name.")
        return value

    @model_validator(mode="after")
    def valid_date_range(self) -> "BudgetInput":
        if self.end_date < self.start_date:
            raise ValueError("End date must be on or after the start date.")
        return self


class BudgetResponse(FinanceInput):
    id: int
    name: str
    limit: int
    start_date: date
    end_date: date
    spent: int
    remaining: int
    percent: int
    status: BudgetStatus


class BudgetListResponse(FinanceInput):
    budgets: list[BudgetResponse]


class SavingsEntryInput(FinanceInput):
    kind: SavingsKind = "deposit"
    amount: int = Field(..., gt=0, le=999_999_999)
    date: date
    description: str = Field("", max_length=200)


class SavingsTransferInput(FinanceInput):
    amount: int = Field(..., gt=0, le=999_999_999)
    budget_id: int = Field(..., gt=0)
    date: date
    description: str = Field("", max_length=200)


class SavingsEntryResponse(FinanceInput):
    id: int
    kind: Literal["deposit", "withdrawal", "budget_transfer"]
    amount: int
    date: date
    description: str
    budget_id: int | None
    budget_name: str | None


class SavingsListResponse(FinanceInput):
    balance: int
    entries: list[SavingsEntryResponse]


class SavingsTransferResponse(FinanceInput):
    savings: SavingsListResponse
    budgets: BudgetListResponse


class LoanInput(FinanceInput):
    kind: LoanKind = "borrowed"
    lender: str = Field(..., min_length=1, max_length=100)
    amount: int = Field(..., gt=0, le=999_999_999)
    date: date
    description: str = Field("", max_length=200)

    @field_validator("lender")
    @classmethod
    def nonblank_lender(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Enter the lender or recipient name.")
        return value


class LoanRepaymentInput(FinanceInput):
    amount: int = Field(..., gt=0, le=999_999_999)
    date: date
    description: str = Field("", max_length=200)


class LoanRepaymentResponse(FinanceInput):
    id: int
    loan_id: int
    amount: int
    date: date
    description: str


class LoanRepaymentHistory(FinanceInput):
    loan_id: int
    repayments: list[LoanRepaymentResponse]


class LoanResponse(FinanceInput):
    id: int
    kind: LoanKind
    lender: str
    amount: int
    date: date
    description: str
    repayments: list[LoanRepaymentResponse]
    repaid: int
    outstanding: int


class LoanGroupResponse(FinanceInput):
    total_borrowed: int = 0
    total_repaid: int = 0
    total_lent: int = 0
    total_returned: int = 0
    outstanding: int
    loans: list[LoanResponse]


class LoanListResponse(FinanceInput):
    borrowed: LoanGroupResponse
    lent: LoanGroupResponse
    total_borrowed: int
    total_repaid: int
    outstanding: int
    loans: list[LoanResponse]
