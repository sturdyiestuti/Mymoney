"""Strict, versioned schema for user-controlled personal backups."""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from backend.app.models.journal import MOODS
from backend.app.schemas.finance import FinanceInput, SpendingCategory, validate_person_name

MAX_BACKUP_RECORDS = 25_000
MAX_DATABASE_INTEGER = 9_223_372_036_854_775_807
BackupId = Annotated[int, Field(strict=True, gt=0, le=MAX_DATABASE_INTEGER)]
PositiveAmount = Annotated[
    int,
    Field(strict=True, gt=0, le=MAX_DATABASE_INTEGER),
]
SignedAmount = Annotated[
    int,
    Field(strict=True, ge=-MAX_DATABASE_INTEGER, le=MAX_DATABASE_INTEGER),
]


class BackupRecord(FinanceInput):
    id: BackupId


class BackupPerson(BackupRecord):
    name: str = Field(..., min_length=1, max_length=40)
    sort_order: int = Field(..., strict=True, ge=0)
    is_archived: bool = Field(..., strict=True)

    @field_validator("name")
    @classmethod
    def valid_person_name(cls, value: str) -> str:
        return validate_person_name(value)


class BackupPeopleLedgerEntry(BackupRecord):
    person_id: BackupId
    amount: SignedAmount
    description: str = Field(..., max_length=200)
    created_at: datetime

    @field_validator("amount")
    @classmethod
    def amount_must_be_nonzero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("People ledger amounts cannot be zero.")
        return value

    @field_validator("created_at")
    @classmethod
    def timezone_aware_created_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Ledger timestamps must include a timezone.")
        return value


class BackupSpending(BackupRecord):
    amount: PositiveAmount
    date: date
    category: SpendingCategory
    description: str = Field(..., max_length=200)
    source_entry_id: BackupId | None


class BackupReceived(BackupRecord):
    amount: PositiveAmount
    date: date
    description: str = Field(..., max_length=200)


class BackupBudget(BackupRecord):
    name: str = Field(..., min_length=1, max_length=60)
    limit_amount: PositiveAmount
    start_date: date
    end_date: date

    @field_validator("name")
    @classmethod
    def nonblank_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Budget names cannot be blank.")
        return value

    @model_validator(mode="after")
    def valid_date_range(self) -> "BackupBudget":
        if self.end_date < self.start_date:
            raise ValueError("Budget end date precedes its start date.")
        return self


class BackupSavingsEntry(BackupRecord):
    kind: Literal["deposit", "withdrawal", "budget_transfer"]
    amount: PositiveAmount
    date: date
    description: str = Field(..., max_length=200)
    budget_id: BackupId | None
    budget_name: str | None = Field(..., max_length=60)

    @model_validator(mode="after")
    def valid_budget_reference(self) -> "BackupSavingsEntry":
        if self.kind == "budget_transfer":
            if self.budget_id is None or not self.budget_name or not self.budget_name.strip():
                raise ValueError("Budget transfers require a budget reference and name.")
        elif self.budget_id is not None or self.budget_name is not None:
            raise ValueError("Only budget transfers can reference a budget.")
        return self


class BackupLoan(BackupRecord):
    kind: Literal["borrowed", "lent"]
    lender: str = Field(..., min_length=1, max_length=100)
    amount: PositiveAmount
    date: date
    description: str = Field(..., max_length=200)

    @field_validator("lender")
    @classmethod
    def nonblank_lender(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Loan names cannot be blank.")
        return value


class BackupLoanRepayment(BackupRecord):
    loan_id: BackupId
    amount: PositiveAmount
    date: date
    description: str = Field(..., max_length=200)


class BackupJournalEntry(BackupRecord):
    entry_date: date
    primary_mood: str | None
    feelings: list[str] = Field(..., max_length=15)
    journal_text: str = Field(..., max_length=12_000)
    skipped: bool = Field(..., strict=True)

    @field_validator("primary_mood")
    @classmethod
    def valid_primary_mood(cls, value: str | None) -> str | None:
        if value is not None and value not in MOODS:
            raise ValueError("Backup contains an unknown primary mood.")
        return value

    @model_validator(mode="after")
    def valid_journal_state(self) -> "BackupJournalEntry":
        if (
            any(feeling not in MOODS for feeling in self.feelings)
            or len(set(self.feelings)) != len(self.feelings)
            or self.primary_mood in self.feelings
        ):
            raise ValueError("Backup contains invalid or duplicate feelings.")
        if self.skipped:
            if self.primary_mood is not None or self.feelings or self.journal_text:
                raise ValueError("Skipped journal check-ins must not contain journal data.")
        elif self.primary_mood is None:
            raise ValueError("Completed journal entries require a primary mood.")
        return self


class BackupData(FinanceInput):
    people: list[BackupPerson] = Field(..., max_length=MAX_BACKUP_RECORDS)
    people_ledger_entries: list[BackupPeopleLedgerEntry] = Field(
        ..., max_length=MAX_BACKUP_RECORDS
    )
    spending: list[BackupSpending] = Field(..., max_length=MAX_BACKUP_RECORDS)
    received: list[BackupReceived] = Field(..., max_length=MAX_BACKUP_RECORDS)
    budgets: list[BackupBudget] = Field(..., max_length=MAX_BACKUP_RECORDS)
    savings_entries: list[BackupSavingsEntry] = Field(
        ..., max_length=MAX_BACKUP_RECORDS
    )
    loans: list[BackupLoan] = Field(..., max_length=MAX_BACKUP_RECORDS)
    loan_repayments: list[BackupLoanRepayment] = Field(
        ..., max_length=MAX_BACKUP_RECORDS
    )
    journal_entries: list[BackupJournalEntry] = Field(
        ..., max_length=MAX_BACKUP_RECORDS
    )

    @model_validator(mode="after")
    def validate_relationships(self) -> "BackupData":
        collections = {
            "people": self.people,
            "people_ledger_entries": self.people_ledger_entries,
            "spending": self.spending,
            "received": self.received,
            "budgets": self.budgets,
            "savings_entries": self.savings_entries,
            "loans": self.loans,
            "loan_repayments": self.loan_repayments,
            "journal_entries": self.journal_entries,
        }
        total_records = 0
        ids_by_collection: dict[str, set[int]] = {}
        for name, records in collections.items():
            total_records += len(records)
            record_ids = [record.id for record in records]
            if len(set(record_ids)) != len(record_ids):
                raise ValueError(f"Backup contains duplicate {name} IDs.")
            ids_by_collection[name] = set(record_ids)
        if total_records > MAX_BACKUP_RECORDS:
            raise ValueError("Backup contains too many records.")

        people_names = [person.name.casefold() for person in self.people]
        if len(set(people_names)) != len(people_names):
            raise ValueError("Backup contains duplicate People names.")
        for entry in self.people_ledger_entries:
            if entry.person_id not in ids_by_collection["people"]:
                raise ValueError("People ledger entry references a missing person.")

        ledger_by_id = {
            entry.id: entry for entry in self.people_ledger_entries
        }
        spending_by_source: dict[int, BackupSpending] = {}
        for entry in self.spending:
            if entry.source_entry_id is None:
                continue
            source = ledger_by_id.get(entry.source_entry_id)
            if source is None or source.amount >= 0:
                raise ValueError("Linked Spending must reference a negative People entry.")
            if entry.source_entry_id in spending_by_source:
                raise ValueError("A People entry cannot have multiple linked Spending records.")
            if entry.category != "Others" or entry.amount != -source.amount:
                raise ValueError("Linked Spending does not match its People entry.")
            spending_by_source[entry.source_entry_id] = entry
        if any(
            entry.amount < 0 and entry.id not in spending_by_source
            for entry in self.people_ledger_entries
        ):
            raise ValueError("Negative People entries must include linked Spending.")

        budget_ids = ids_by_collection["budgets"]
        for entry in self.savings_entries:
            if entry.kind == "budget_transfer" and entry.budget_id not in budget_ids:
                raise ValueError("Savings transfer references a missing budget.")

        loans_by_id = {loan.id: loan for loan in self.loans}
        repaid_by_loan: dict[int, int] = {}
        for repayment in self.loan_repayments:
            loan = loans_by_id.get(repayment.loan_id)
            if loan is None:
                raise ValueError("Loan repayment references a missing loan.")
            repaid_by_loan[loan.id] = repaid_by_loan.get(loan.id, 0) + repayment.amount
        if any(
            repaid_by_loan.get(loan.id, 0) > loan.amount
            for loan in self.loans
        ):
            raise ValueError("Loan repayments exceed the original loan amount.")

        journal_dates = [entry.entry_date for entry in self.journal_entries]
        if len(set(journal_dates)) != len(journal_dates):
            raise ValueError("Backup contains multiple journal entries for one date.")

        return self


class PersonalBackup(FinanceInput):
    format: Literal["mymoney-personal-backup"]
    format_version: Literal[1]
    exported_at: datetime
    application_version: str = Field(..., min_length=1, max_length=80)
    integrity_hmac: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    data: BackupData

    @field_validator("exported_at")
    @classmethod
    def timezone_aware_exported_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Export timestamp must include a timezone.")
        return value


class BackupPreviewResponse(FinanceInput):
    format_version: Literal[1]
    application_version: str
    exported_at: datetime
    records: dict[str, int]
    already_present: dict[str, int]
    will_restore: dict[str, int]
    total_records: int
    confirmation_phrase: Literal["RESTORE MY DATA"]
    behavior: Literal["additive_only"]


class BackupRestoreResponse(FinanceInput):
    restored: dict[str, int]
    already_present: dict[str, int]
    total_restored: int
