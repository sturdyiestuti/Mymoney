"""Authenticated, additive personal backup export and restore operations."""

import hashlib
import hmac
import json
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import ConfigurationError, settings
from backend.app.models import (
    Budget,
    JournalEntry,
    Loan,
    LoanRepayment,
    PeopleLedgerEntry,
    Person,
    Received,
    SavingsEntry,
    Spending,
    User,
)
from backend.app.schemas.backup import (
    BackupBudget,
    BackupData,
    BackupJournalEntry,
    BackupLoan,
    BackupLoanRepayment,
    BackupPeopleLedgerEntry,
    BackupPerson,
    BackupPreviewResponse,
    BackupReceived,
    BackupRestoreResponse,
    BackupSavingsEntry,
    BackupSpending,
    PersonalBackup,
)

BACKUP_APPLICATION_VERSION = "unreleased"
BACKUP_FORMAT = "mymoney-personal-backup"
BACKUP_FORMAT_VERSION = 1
RESTORE_CONFIRMATION_PHRASE = "RESTORE MY DATA"

_RECORD_SPECS = (
    ("people", Person, BackupPerson),
    ("budgets", Budget, BackupBudget),
    ("people_ledger_entries", PeopleLedgerEntry, BackupPeopleLedgerEntry),
    ("spending", Spending, BackupSpending),
    ("received", Received, BackupReceived),
    ("savings_entries", SavingsEntry, BackupSavingsEntry),
    ("loans", Loan, BackupLoan),
    ("loan_repayments", LoanRepayment, BackupLoanRepayment),
    ("journal_entries", JournalEntry, BackupJournalEntry),
)


class DuplicateBackupKey(ValueError):
    """Raised when a JSON object contains the same key more than once."""


def _backup_signature(
    user_id: UUID,
    backup: PersonalBackup,
) -> str:
    try:
        configured_secret = settings.get_auth_csrf_hmac_secret()
    except ConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Backup integrity validation is not configured.",
        ) from error
    derived_key = hmac.new(
        configured_secret.encode("utf-8"),
        b"mymoney-personal-backup-integrity-v1",
        hashlib.sha256,
    ).digest()
    unsigned = backup.model_dump(mode="json", exclude={"integrity_hmac"})
    canonical = json.dumps(
        unsigned,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    signed_payload = user_id.bytes + b"\0" + canonical
    return hmac.new(derived_key, signed_payload, hashlib.sha256).hexdigest()


def seal_personal_backup(user_id: UUID, backup: PersonalBackup) -> PersonalBackup:
    """Bind the contents to the exporting account without including its ID."""
    return backup.model_copy(
        update={"integrity_hmac": _backup_signature(user_id, backup)}
    )


def verify_personal_backup_owner(user_id: UUID, backup: PersonalBackup) -> None:
    expected_signature = _backup_signature(user_id, backup)
    if not hmac.compare_digest(backup.integrity_hmac, expected_signature):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Backup is not valid for this account or has been altered.",
        )


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateBackupKey("Duplicate JSON object key.")
        result[key] = value
    return result


def parse_personal_backup(payload: bytes) -> PersonalBackup:
    """Parse strict JSON and return a validated personal backup."""
    try:
        parsed = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_json_keys,
        )
        return PersonalBackup.model_validate(parsed)
    except (UnicodeDecodeError, json.JSONDecodeError, DuplicateBackupKey, RecursionError):
        raise HTTPException(
            status_code=422,
            detail="Backup file is not valid supported JSON.",
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail="Backup file contains invalid or inconsistent data.",
        ) from None


def _backup_data_from_models(
    people: list[Person],
    ledger: list[PeopleLedgerEntry],
    spending: list[Spending],
    received: list[Received],
    budgets: list[Budget],
    savings: list[SavingsEntry],
    loans: list[Loan],
    repayments: list[LoanRepayment],
    journals: list[JournalEntry],
) -> BackupData:
    return BackupData(
        people=[
            BackupPerson(
                id=record.id,
                name=record.name,
                sort_order=record.sort_order,
                is_archived=record.is_archived,
            )
            for record in people
        ],
        people_ledger_entries=[
            BackupPeopleLedgerEntry(
                id=record.id,
                person_id=record.person_id,
                amount=record.amount,
                description=record.description,
                created_at=record.created_at,
            )
            for record in ledger
        ],
        spending=[
            BackupSpending(
                id=record.id,
                amount=record.amount,
                date=record.date,
                category=record.category,
                description=record.description,
                source_entry_id=record.source_entry_id,
            )
            for record in spending
        ],
        received=[
            BackupReceived(
                id=record.id,
                amount=record.amount,
                date=record.date,
                description=record.description,
            )
            for record in received
        ],
        budgets=[
            BackupBudget(
                id=record.id,
                name=record.name,
                limit_amount=record.limit_amount,
                start_date=record.start_date,
                end_date=record.end_date,
            )
            for record in budgets
        ],
        savings_entries=[
            BackupSavingsEntry(
                id=record.id,
                kind=record.kind,
                amount=record.amount,
                date=record.date,
                description=record.description,
                budget_id=record.budget_id,
                budget_name=record.budget_name,
            )
            for record in savings
        ],
        loans=[
            BackupLoan(
                id=record.id,
                kind=record.kind,
                lender=record.lender,
                amount=record.amount,
                date=record.date,
                description=record.description,
            )
            for record in loans
        ],
        loan_repayments=[
            BackupLoanRepayment(
                id=record.id,
                loan_id=record.loan_id,
                amount=record.amount,
                date=record.date,
                description=record.description,
            )
            for record in repayments
        ],
        journal_entries=[
            BackupJournalEntry(
                id=record.id,
                entry_date=record.entry_date,
                primary_mood=record.primary_mood,
                feelings=record.feelings,
                journal_text=record.journal_text,
                skipped=record.skipped,
            )
            for record in journals
        ],
    )


async def export_personal_backup(
    user_id: UUID,
    session: AsyncSession,
) -> PersonalBackup:
    """Export only the caller's financial and journal records."""
    rows_by_model: dict[type, list[Any]] = {}
    for _, model, _ in _RECORD_SPECS:
        rows_by_model[model] = list(
            await session.scalars(
                select(model)
                .where(model.user_id == user_id)
                .order_by(model.id)
            )
        )

    data = _backup_data_from_models(
        rows_by_model[Person],
        rows_by_model[PeopleLedgerEntry],
        rows_by_model[Spending],
        rows_by_model[Received],
        rows_by_model[Budget],
        rows_by_model[SavingsEntry],
        rows_by_model[Loan],
        rows_by_model[LoanRepayment],
        rows_by_model[JournalEntry],
    )
    backup = PersonalBackup(
        format=BACKUP_FORMAT,
        format_version=BACKUP_FORMAT_VERSION,
        exported_at=datetime.now(timezone.utc),
        application_version=BACKUP_APPLICATION_VERSION,
        integrity_hmac="0" * 64,
        data=data,
    )
    return seal_personal_backup(user_id, backup)


async def _load_owned_records(
    user_id: UUID,
    session: AsyncSession,
) -> dict[str, list[Any]]:
    owned: dict[str, list[Any]] = {}
    for collection, model, _ in _RECORD_SPECS:
        owned[collection] = list(
            await session.scalars(
                select(model)
                .where(model.user_id == user_id)
                .order_by(model.id)
            )
        )
    return owned


def _record_is_identical(existing: Any, incoming: Any) -> bool:
    values = incoming.model_dump(mode="python")
    return all(getattr(existing, field) == value for field, value in values.items())


def _raise_conflict() -> None:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=(
            "Backup conflicts with existing account data or record IDs. "
            "No records were changed."
        ),
    )


def _analyze_restore(
    backup: PersonalBackup,
    owned: dict[str, list[Any]],
) -> tuple[dict[str, int], dict[str, int]]:
    already_present: dict[str, int] = {}
    will_restore: dict[str, int] = {}
    incoming_data = backup.data.model_dump(mode="python")

    for collection, _, schema in _RECORD_SPECS:
        existing_by_id = {record.id: record for record in owned[collection]}
        matches = 0
        for incoming_data_row in incoming_data[collection]:
            incoming = schema.model_validate(incoming_data_row)
            existing = existing_by_id.get(incoming.id)
            if existing is not None:
                if not _record_is_identical(existing, incoming):
                    _raise_conflict()
                matches += 1
        already_present[collection] = matches
        will_restore[collection] = len(incoming_data[collection]) - matches

    existing_people_by_name = {
        record.name.casefold(): record for record in owned["people"]
    }
    for incoming in backup.data.people:
        same_name = existing_people_by_name.get(incoming.name.casefold())
        if same_name is not None and same_name.id != incoming.id:
            _raise_conflict()

    existing_journal_dates = {
        record.entry_date: record for record in owned["journal_entries"]
    }
    for incoming in backup.data.journal_entries:
        same_date = existing_journal_dates.get(incoming.entry_date)
        if same_date is not None and same_date.id != incoming.id:
            _raise_conflict()

    existing_linked_spending = {
        record.source_entry_id: record
        for record in owned["spending"]
        if record.source_entry_id is not None
    }
    for incoming in backup.data.spending:
        if incoming.source_entry_id is None:
            continue
        same_source = existing_linked_spending.get(incoming.source_entry_id)
        if same_source is not None and same_source.id != incoming.id:
            _raise_conflict()

    return already_present, will_restore


async def preview_personal_restore(
    user_id: UUID,
    backup: PersonalBackup,
    session: AsyncSession,
) -> BackupPreviewResponse:
    verify_personal_backup_owner(user_id, backup)
    owned = await _load_owned_records(user_id, session)
    already_present, will_restore = _analyze_restore(backup, owned)
    records = {
        collection: len(getattr(backup.data, collection))
        for collection, _, _ in _RECORD_SPECS
    }
    return BackupPreviewResponse(
        format_version=backup.format_version,
        application_version=backup.application_version,
        exported_at=backup.exported_at,
        records=records,
        already_present=already_present,
        will_restore=will_restore,
        total_records=sum(records.values()),
        confirmation_phrase=RESTORE_CONFIRMATION_PHRASE,
        behavior="additive_only",
    )


async def _advance_id_sequence(
    session: AsyncSession,
    model: type,
    incoming_records: list[Any],
) -> None:
    if not incoming_records:
        return
    sequence_name = await session.scalar(
        text("SELECT pg_get_serial_sequence(:table_name, 'id')"),
        {"table_name": model.__tablename__},
    )
    if sequence_name is None:
        raise RuntimeError(f"No ID sequence exists for {model.__tablename__}.")
    last_value = await session.scalar(
        text("SELECT pg_sequence_last_value(CAST(:sequence_name AS regclass))"),
        {"sequence_name": sequence_name},
    )
    backup_max = max(record.id for record in incoming_records)
    sequence_value = max(backup_max, last_value or 0)
    await session.execute(
        text("SELECT setval(CAST(:sequence_name AS regclass), :sequence_value, true)"),
        {"sequence_name": sequence_name, "sequence_value": sequence_value},
    )


async def restore_personal_backup(
    user_id: UUID,
    backup: PersonalBackup,
    session: AsyncSession,
) -> BackupRestoreResponse:
    """Add missing records atomically without replacing existing account data."""
    verify_personal_backup_owner(user_id, backup)
    added: dict[str, int] = {}
    already_present: dict[str, int] = {}
    prepared: list[tuple[str, type, list[dict[str, Any]]]] = []

    try:
        async with session.begin():
            account_exists = await session.scalar(
                select(User.id).where(User.id == user_id).with_for_update()
            )
            if account_exists is None:
                raise HTTPException(status_code=404, detail="Account not found.")

            owned = await _load_owned_records(user_id, session)
            already_present, _ = _analyze_restore(backup, owned)
            for collection, model, _ in _RECORD_SPECS:
                existing_by_id = {record.id: record for record in owned[collection]}
                new_records = []
                for record in getattr(backup.data, collection):
                    existing = existing_by_id.get(record.id)
                    if existing is not None:
                        continue
                    values = record.model_dump(mode="python")
                    values["user_id"] = user_id
                    new_records.append(values)
                prepared.append((collection, model, new_records))

            for collection, model, new_records in prepared:
                added[collection] = len(new_records)
                session.add_all(model(**record) for record in new_records)
                await session.flush()

            for collection, model, new_records in prepared:
                await _advance_id_sequence(
                    session,
                    model,
                    [
                        next(
                            record
                            for record in getattr(backup.data, collection)
                            if record.id == values["id"]
                        )
                        for values in new_records
                    ],
                )
    except IntegrityError:
        _raise_conflict()

    return BackupRestoreResponse(
        restored=added,
        already_present=already_present,
        total_restored=sum(added.values()),
    )
