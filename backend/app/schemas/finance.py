"""Request and response schemas for user-owned financial records."""

import re
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

RESERVED_PEOPLE_NAMES = frozenset({
    "backups",
    "budgets",
    "charts",
    "incoming",
    "journal",
    "people",
    "predictions",
    "reports",
    "restore",
    "spending",
})
PERSON_NAME_PATTERN = re.compile(r"^[^/\\]+$")
SpendingCategory = Literal[
    "Transport",
    "Date",
    "Clothes",
    "Education",
    "Medicine",
    "Home",
    "Others",
    "Supplies",
    "Health",
    "Gift",
]


def validate_person_name(value: str) -> str:
    name = value.strip()
    if (
        not name
        or len(name) > 40
        or name in {".", ".."}
        or not PERSON_NAME_PATTERN.fullmatch(name)
        or name.casefold() in RESERVED_PEOPLE_NAMES
    ):
        raise ValueError("Enter a valid person name.")
    return name


class FinanceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PersonCreate(FinanceInput):
    name: str = Field(..., min_length=1, max_length=40)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        return validate_person_name(value)


class PersonUpdate(PersonCreate):
    pass


class PersonSummary(BaseModel):
    id: int
    name: str
    sort_order: int
    is_archived: bool
    net: int
    entries: int


class PeopleListResponse(BaseModel):
    people: list[PersonSummary]
    archived_people: list[PersonSummary]


class LedgerEntryCreate(FinanceInput):
    amount: int
    description: str = Field("", max_length=200)

    @field_validator("amount")
    @classmethod
    def nonzero_amount(cls, value: int) -> int:
        if value == 0:
            raise ValueError("Amount cannot be 0.")
        return value


class LedgerEntryResponse(BaseModel):
    id: int
    person_id: int
    person: str
    amount: int
    description: str
    created_at: datetime


class PeopleLedgerResponse(BaseModel):
    person: str
    net: int
    entries: list[LedgerEntryResponse]


class SpendingInput(FinanceInput):
    amount: int = Field(..., gt=0)
    date: date
    category: SpendingCategory
    description: str = Field("", max_length=200)


class SpendingResponse(BaseModel):
    id: int
    amount: int
    date: date
    category: str
    description: str
    source_entry_id: int | None


class SpendingListResponse(BaseModel):
    total: int
    shown_total: int
    filtered: bool
    entries: list[SpendingResponse]


class ReceivedInput(FinanceInput):
    amount: int = Field(..., gt=0)
    date: date
    description: str = Field("", max_length=200)


class ReceivedResponse(BaseModel):
    id: int
    amount: int
    date: date
    description: str


class ReceivedListResponse(BaseModel):
    total: int
    entries: list[ReceivedResponse]
