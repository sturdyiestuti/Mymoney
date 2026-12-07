"""Database-free validation tests for personal backup documents."""

import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from backend.app.schemas.backup import PersonalBackup
from backend.app.services.backup import (
    parse_personal_backup,
    seal_personal_backup,
    verify_personal_backup_owner,
)


def _backup_data() -> dict:
    return {
        "people": [],
        "people_ledger_entries": [],
        "spending": [],
        "received": [],
        "budgets": [],
        "savings_entries": [],
        "loans": [],
        "loan_repayments": [],
        "journal_entries": [],
    }


def _backup(**updates) -> dict:
    value = {
        "format": "mymoney-personal-backup",
        "format_version": 1,
        "exported_at": "2026-12-02T10:00:00+00:00",
        "application_version": "unreleased",
        "integrity_hmac": "0" * 64,
        "data": _backup_data(),
    }
    value.update(updates)
    return value


def test_valid_empty_backup_is_accepted():
    backup = PersonalBackup.model_validate(_backup())

    assert backup.format_version == 1
    assert backup.data.people == []


def test_backup_rejects_duplicate_json_keys_and_unsupported_version():
    with pytest.raises(HTTPException) as duplicate_error:
        parse_personal_backup(
            b'{"format":"mymoney-personal-backup","format":"other"}'
        )
    assert duplicate_error.value.status_code == 422

    with pytest.raises(HTTPException) as version_error:
        parse_personal_backup(
            json.dumps(_backup(format_version=2)).encode("utf-8")
        )
    assert version_error.value.status_code == 422


@pytest.mark.parametrize(
    "collection,records",
    [
        (
            "people",
            [
                {"id": 1, "name": "SP", "sort_order": 0, "is_archived": False},
                {"id": 1, "name": "NP", "sort_order": 1, "is_archived": False},
            ],
        ),
        (
            "people_ledger_entries",
            [
                {
                    "id": 1,
                    "person_id": 999,
                    "amount": 25,
                    "description": "orphan",
                    "created_at": "2026-12-02T10:00:00+00:00",
                }
            ],
        ),
        (
            "spending",
            [
                {
                    "id": 1,
                    "amount": 10,
                    "date": "2026-12-02",
                    "category": "not-a-category",
                    "description": "",
                    "source_entry_id": None,
                }
            ],
        ),
        (
            "loan_repayments",
            [
                {
                    "id": 1,
                    "loan_id": 999,
                    "amount": 1,
                    "date": "2026-12-02",
                    "description": "",
                }
            ],
        ),
        (
            "journal_entries",
            [
                {
                    "id": 1,
                    "entry_date": "2026-12-02",
                    "primary_mood": "Unknown",
                    "feelings": [],
                    "journal_text": "private",
                    "skipped": False,
                }
            ],
        ),
    ],
)
def test_backup_rejects_duplicate_ids_and_malformed_relationships(
    collection,
    records,
):
    data = _backup_data()
    data[collection] = records

    with pytest.raises(ValueError):
        PersonalBackup.model_validate(_backup(data=data))


def test_backup_rejects_account_ownership_and_authentication_fields():
    malicious_data = _backup_data()
    malicious_data["people"] = [
        {
            "id": 1,
            "user_id": "00000000-0000-0000-0000-000000000001",
            "name": "SP",
            "sort_order": 0,
            "is_archived": False,
        }
    ]

    with pytest.raises(ValueError):
        PersonalBackup.model_validate(_backup(data=malicious_data))

    with pytest.raises(ValueError):
        PersonalBackup.model_validate(
            _backup(password_hash="not-allowed")
        )


def test_backup_signature_binds_content_to_authenticated_user(monkeypatch):
    monkeypatch.setenv(
        "AUTH_CSRF_HMAC_SECRET",
        "backup-integrity-test-secret-value-with-32-bytes",
    )
    user_a = uuid4()
    user_b = uuid4()
    backup = seal_personal_backup(user_a, PersonalBackup.model_validate(_backup()))

    verify_personal_backup_owner(user_a, backup)
    with pytest.raises(HTTPException) as account_error:
        verify_personal_backup_owner(user_b, backup)
    assert account_error.value.status_code == 403

    modified = backup.model_copy(update={"application_version": "tampered"})
    with pytest.raises(HTTPException) as integrity_error:
        verify_personal_backup_owner(user_a, modified)
    assert integrity_error.value.status_code == 403


def test_backup_signature_fails_closed_without_auth_csrf_secret(monkeypatch):
    monkeypatch.delenv("AUTH_CSRF_HMAC_SECRET", raising=False)
    with pytest.raises(HTTPException) as error:
        seal_personal_backup(uuid4(), PersonalBackup.model_validate(_backup()))

    assert error.value.status_code == 503


def test_backup_requires_linked_spending_for_negative_people_entries():
    data = _backup_data()
    data["people"] = [
        {"id": 1, "name": "SP", "sort_order": 0, "is_archived": False}
    ]
    data["people_ledger_entries"] = [
        {
            "id": 4,
            "person_id": 1,
            "amount": -50,
            "description": "paid for person",
            "created_at": "2026-12-02T10:00:00+00:00",
        }
    ]

    with pytest.raises(ValueError, match="Negative People entries"):
        PersonalBackup.model_validate(_backup(data=data))
