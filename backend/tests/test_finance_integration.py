"""PostgreSQL integration tests for tenant-scoped financial endpoints.

Run explicitly with MYMONEY_RUN_PG_INTEGRATION=1. The target is restricted by
the application configuration to local PostgreSQL database mymoney_test_pg.
"""

import asyncio
import json
import os
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, func, select, text

from backend.app.core.config import settings
from backend.app.core.database import async_session_factory, engine
from backend.app.core.security import (
    generate_csrf_token,
    generate_session_token,
    hash_session_token,
)
from backend.app.main import app
from backend.app.models import (
    DemoWorkspace,
    PeopleLedgerEntry,
    Person,
    Spending,
    User,
    UserSession,
)
from backend.app.schemas.auth import UserSafeDetails
from backend.app.schemas.backup import PersonalBackup
from backend.app.services.finance import create_default_people, synchronize_people_spending
from backend.app.services.backup import seal_personal_backup
from backend.app.services.demo import create_demo_workspace, cleanup_expired_demo_workspaces

pytestmark = pytest.mark.skipif(
    os.environ.get("MYMONEY_RUN_PG_INTEGRATION") != "1",
    reason="Set MYMONEY_RUN_PG_INTEGRATION=1 to use the approved PostgreSQL test database.",
)

CSRF_SECRET = "stage3a-test-csrf-secret-with-at-least-32-bytes"


def _synthetic_statement_pdf() -> bytes:
    content = b"BT /F1 12 Tf 72 720 Td (2026-12-01 Grocery Market 50 DEBIT) Tj ET"
    stream = (
        b"<< /Length "
        + str(len(content)).encode("ascii")
        + b" >>\nstream\n"
        + content
        + b"\nendstream"
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        stream,
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for object_number, body in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{object_number} 0 obj\n".encode("ascii"))
        pdf.extend(body + b"\nendobj\n")

    xref_offset = len(pdf)
    pdf.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        pdf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(pdf)


async def _asgi_request(
    method: str,
    target: str,
    *,
    payload: dict | None = None,
    raw_body: bytes | None = None,
    session_token: str | None = None,
    csrf_token: str | None = None,
    demo_session_token: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    path, _, query = target.partition("?")
    body = (
        raw_body
        if raw_body is not None
        else b"" if payload is None else json.dumps(payload).encode("utf-8")
    )
    headers = [(b"host", b"testserver")]
    has_content_type = extra_headers is not None and any(
        name.lower() == "content-type" for name in extra_headers
    )
    if (payload is not None or raw_body is not None) and not has_content_type:
        headers.append((b"content-type", b"application/json"))
    if extra_headers is not None:
        headers.extend(
            (name.lower().encode("ascii"), value.encode("ascii"))
            for name, value in extra_headers.items()
        )
    cookie_pairs = []
    if session_token is not None:
        cookie_pairs.append(f"mymoney_session={session_token}")
    if demo_session_token is not None:
        cookie_pairs.append(f"mymoney_demo_session={demo_session_token}")
    if csrf_token is not None:
        cookie_pairs.append(f"mymoney_csrf={csrf_token}")
        headers.append((b"x-csrf-token", csrf_token.encode("ascii")))
    if cookie_pairs:
        headers.append((b"cookie", "; ".join(cookie_pairs).encode("ascii")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query.encode("ascii"),
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 42000),
        "server": ("testserver", 80),
        "state": {},
    }
    received = False
    messages = []

    async def receive():
        nonlocal received
        if not received:
            received = True
            return {
                "type": "http.request",
                "body": body,
                "more_body": False,
            }
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    response_start = next(message for message in messages if message["type"] == "http.response.start")
    response_body = b"".join(
        message.get("body", b"")
        for message in messages
        if message["type"] == "http.response.body"
    )
    return response_start["status"], (
        json.loads(response_body.decode("utf-8")) if response_body else {}
    )


@pytest_asyncio.fixture
async def two_accounts(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("AUTH_CSRF_HMAC_SECRET", CSRF_SECRET)

    target = urlsplit(settings.get_verified_test_db_url())
    assert (
        target.scheme,
        target.hostname,
        target.port,
        target.path.lstrip("/"),
    ) == ("postgresql+asyncpg", "localhost", 5432, "mymoney_test_pg")

    synthetic_user_ids = []
    accounts = {}
    try:
        async with async_session_factory() as session:
            revision = await session.scalar(text("SELECT version_num FROM alembic_version"))
            assert revision == "0006_demo_import_dedupe"
            await session.rollback()

            async with session.begin():
                for label in ("a", "b"):
                    user = User(
                        username=f"stage3a_{label}_{uuid.uuid4().hex[:12]}",
                        email=f"stage3a_{label}_{uuid.uuid4().hex}@example.test",
                        hashed_password="$argon2id$integration-test-placeholder",
                        is_verified=True,
                        is_active=True,
                        is_demo=False,
                    )
                    session.add(user)
                    await session.flush()
                    synthetic_user_ids.append(user.id)
                    create_default_people(session, user.id)
                    await session.flush()

                    raw_session_token = generate_session_token()
                    now = datetime.now(timezone.utc)
                    session.add(
                        UserSession(
                            user_id=user.id,
                            session_token_hash=hash_session_token(raw_session_token),
                            last_active_at=now,
                            idle_expires_at=now + timedelta(days=14),
                            absolute_expires_at=now + timedelta(days=30),
                        )
                    )
                    await session.flush()
                    accounts[label] = {
                        "user_id": user.id,
                        "user": UserSafeDetails(
                            user_id=user.id,
                            username=user.username,
                            email=user.email,
                            is_verified=True,
                        ),
                        "session_token": raw_session_token,
                        "csrf_token": generate_csrf_token(raw_session_token),
                    }

        yield accounts
    finally:
        if synthetic_user_ids:
            async with async_session_factory() as session:
                async with session.begin():
                    await session.execute(
                        delete(User).where(User.id.in_(synthetic_user_ids))
                    )
        await engine.dispose()


@pytest.mark.asyncio
async def test_authentication_and_cross_user_crud_isolation(two_accounts):
    account_a = two_accounts["a"]
    account_b = two_accounts["b"]

    status_code, _ = await _asgi_request("GET", "/api/people")
    assert status_code == 401
    status_code, _ = await _asgi_request(
        "GET",
        "/api/people",
        session_token="invalid-session-token",
    )
    assert status_code == 401

    status_code, people_a = await _asgi_request(
        "GET",
        "/api/people",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert [person["name"] for person in people_a["people"]] == ["SP", "NP", "PP"]
    status_code, people_b = await _asgi_request(
        "GET",
        "/api/people",
        session_token=account_b["session_token"],
    )
    assert status_code == 200
    person_a_id = people_a["people"][0]["id"]
    person_b_id = people_b["people"][0]["id"]

    status_code, _ = await _asgi_request(
        "POST",
        "/api/spending",
        payload={
            "amount": 110,
            "date": "2026-12-01",
            "category": "Home",
            "description": "A private record",
            "user_id": str(account_b["user_id"]),
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 422

    status_code, spending_a = await _asgi_request(
        "POST",
        "/api/spending",
        payload={
            "amount": 110,
            "date": "2026-12-01",
            "category": "Home",
            "description": "A private record",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    spending_a_id = spending_a["entries"][0]["id"]

    status_code, spending_b = await _asgi_request(
        "POST",
        "/api/spending",
        payload={
            "amount": 220,
            "date": "2026-12-01",
            "category": "Health",
            "description": "B private record",
        },
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201
    spending_b_id = spending_b["entries"][0]["id"]

    status_code, visible_spending = await _asgi_request(
        "GET",
        "/api/spending",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert {item["id"] for item in visible_spending["entries"]} == {spending_a_id}
    assert visible_spending["total"] == 110

    for method in ("PUT", "DELETE"):
        status_code, _ = await _asgi_request(
            method,
            f"/api/spending/{spending_b_id}",
            payload={
                "amount": 999,
                "date": "2026-12-02",
                "category": "Home",
                "description": "tampered",
            } if method == "PUT" else None,
            session_token=account_a["session_token"],
            csrf_token=account_a["csrf_token"],
        )
        assert status_code == 404


    status_code, received_b = await _asgi_request(
        "POST",
        "/api/received",
        payload={
            "amount": 330,
            "date": "2026-12-01",
            "description": "B received",
        },
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201
    received_b_id = received_b["entries"][0]["id"]
    status_code, received_a = await _asgi_request(
        "POST",
        "/api/received",
        payload={
            "amount": 40,
            "date": "2026-12-01",
            "description": "A received",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    assert received_a["total"] == 40
    status_code, visible_received = await _asgi_request(
        "GET",
        "/api/received",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert {item["amount"] for item in visible_received["entries"]} == {40}

    for method in ("PUT", "DELETE"):
        status_code, _ = await _asgi_request(
            method,
            f"/api/received/{received_b_id}",
            payload={
                "amount": 999,
                "date": "2026-12-02",
                "description": "tampered",
            } if method == "PUT" else None,
            session_token=account_a["session_token"],
            csrf_token=account_a["csrf_token"],
        )
        assert status_code == 404

    status_code, _ = await _asgi_request(
        "POST",
        "/api/people",
        payload={
            "name": "Spoofed",
            "user_id": str(account_b["user_id"]),
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 422

    status_code, _ = await _asgi_request(
        "POST",
        f"/api/people/{person_b_id}/entries",
        payload={"amount": -50, "description": "B entry"},
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201
    async with async_session_factory() as session:
        b_entry = await session.scalar(
            select(PeopleLedgerEntry)
            .where(
                PeopleLedgerEntry.user_id == account_b["user_id"],
                PeopleLedgerEntry.person_id == person_b_id,
            )
        )
    assert b_entry is not None

    status_code, _ = await _asgi_request(
        "GET",
        f"/api/people/{person_b_id}/entries",
        session_token=account_a["session_token"],
    )
    assert status_code == 404
    status_code, _ = await _asgi_request(
        "PUT",
        f"/api/people/{person_b_id}/entries/{b_entry.id}",
        payload={"amount": 100, "description": "tampered"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 404
    status_code, _ = await _asgi_request(
        "DELETE",
        f"/api/people/{person_b_id}/entries/{b_entry.id}",
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 404
    status_code, _ = await _asgi_request(
        "PUT",
        f"/api/people/{person_b_id}",
        payload={"name": "B renamed"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 404
    status_code, _ = await _asgi_request(
        "POST",
        f"/api/people/{person_b_id}/archive",
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 404

    status_code, _ = await _asgi_request(
        "POST",
        "/api/received",
        payload={
            "amount": 25,
            "date": "2026-12-01",
            "description": "blocked without CSRF",
        },
        session_token=account_a["session_token"],
    )
    assert status_code == 403

    assert person_a_id != person_b_id
    assert spending_a_id != spending_b_id


@pytest.mark.asyncio
async def test_signed_people_ledger_syncs_others_spending_transactionally(
    two_accounts,
):
    account = two_accounts["a"]
    status_code, people = await _asgi_request(
        "GET",
        "/api/people",
        session_token=account["session_token"],
    )
    assert status_code == 200
    person_id = people["people"][0]["id"]

    status_code, ledger = await _asgi_request(
        "POST",
        f"/api/people/{person_id}/entries",
        payload={"amount": -250, "description": ""},
        session_token=account["session_token"],
        csrf_token=account["csrf_token"],
    )
    assert status_code == 201
    negative_id = ledger["entries"][0]["id"]
    assert ledger["net"] == -250

    async with async_session_factory() as session:
        async with session.begin():
            linked = await session.scalar(
                select(Spending)
                .where(
                    Spending.user_id == account["user_id"],
                    Spending.source_entry_id == negative_id,
                )
                .with_for_update()
            )
            assert linked is not None
            assert (linked.amount, linked.category, linked.description) == (
                250,
                "Others",
                "People payment: SP",
            )
            original_date = linked.date
            entry = await session.scalar(
                select(PeopleLedgerEntry)
                .where(
                    PeopleLedgerEntry.id == negative_id,
                    PeopleLedgerEntry.user_id == account["user_id"],
                )
                .with_for_update()
            )
            person = await session.scalar(
                select(Person).where(
                    Person.id == person_id,
                    Person.user_id == account["user_id"],
                )
            )
            user_timezone = await session.scalar(
                select(User.timezone).where(User.id == account["user_id"])
            )
            await synchronize_people_spending(
                session,
                entry,
                person,
                user_timezone,
            )
            await synchronize_people_spending(
                session,
                entry,
                person,
                user_timezone,
            )
        linked_count = await session.scalar(
            select(func.count(Spending.id)).where(
                Spending.user_id == account["user_id"],
                Spending.source_entry_id == negative_id,
            )
        )
        assert linked_count == 1

    status_code, _ = await _asgi_request(
        "PUT",
        f"/api/people/{person_id}",
        payload={"name": "SP New"},
        session_token=account["session_token"],
        csrf_token=account["csrf_token"],
    )
    assert status_code == 200
    async with async_session_factory() as session:
        linked = await session.scalar(
            select(Spending).where(Spending.source_entry_id == negative_id)
        )
        assert linked.description == "People payment: SP New"
        assert linked.date == original_date

    status_code, ledger = await _asgi_request(
        "PUT",
        f"/api/people/{person_id}/entries/{negative_id}",
        payload={"amount": -400, "description": "Groceries"},
        session_token=account["session_token"],
        csrf_token=account["csrf_token"],
    )
    assert status_code == 200
    assert ledger["net"] == -400
    async with async_session_factory() as session:
        linked = await session.scalar(
            select(Spending).where(Spending.source_entry_id == negative_id)
        )
        assert (linked.amount, linked.category, linked.description) == (
            400,
            "Others",
            "Groceries",
        )

    for method in ("PUT", "DELETE"):
        status_code, _ = await _asgi_request(
            method,
            f"/api/spending/{linked.id}",
            payload={
                "amount": 1,
                "date": "2026-12-02",
                "category": "Home",
                "description": "forbidden edit",
            } if method == "PUT" else None,
            session_token=account["session_token"],
            csrf_token=account["csrf_token"],
        )
        assert status_code == 409

    status_code, ledger = await _asgi_request(
        "PUT",
        f"/api/people/{person_id}/entries/{negative_id}",
        payload={"amount": 100, "description": "Repaid"},
        session_token=account["session_token"],
        csrf_token=account["csrf_token"],
    )
    assert status_code == 200
    assert ledger["net"] == 100
    async with async_session_factory() as session:
        linked = await session.scalar(
            select(Spending).where(Spending.source_entry_id == negative_id)
        )
        assert linked is None

    status_code, positive_ledger = await _asgi_request(
        "POST",
        f"/api/people/{person_id}/entries",
        payload={"amount": 75, "description": "They paid"},
        session_token=account["session_token"],
        csrf_token=account["csrf_token"],
    )
    assert status_code == 201
    positive_id = positive_ledger["entries"][0]["id"]
    async with async_session_factory() as session:
        assert await session.scalar(
            select(Spending.id).where(Spending.source_entry_id == positive_id)
        ) is None

    status_code, ledger = await _asgi_request(
        "POST",
        f"/api/people/{person_id}/entries",
        payload={"amount": -150, "description": "Shared meal"},
        session_token=account["session_token"],
        csrf_token=account["csrf_token"],
    )
    assert status_code == 201
    removable_id = ledger["entries"][0]["id"]
    async with async_session_factory() as session:
        assert await session.scalar(
            select(Spending.id).where(Spending.source_entry_id == removable_id)
        ) is not None

    status_code, _ = await _asgi_request(
        "DELETE",
        f"/api/people/{person_id}/entries/{removable_id}",
        session_token=account["session_token"],
        csrf_token=account["csrf_token"],
    )
    assert status_code == 200
    async with async_session_factory() as session:
        assert await session.scalar(
            select(Spending.id).where(Spending.source_entry_id == removable_id)
        ) is None


@pytest.mark.asyncio
async def test_budget_overlap_status_order_and_tenant_isolation(two_accounts):
    account_a = two_accounts["a"]
    account_b = two_accounts["b"]
    today = datetime.now(timezone.utc).date()

    async def create_budget(account, name, start, end, limit=1000, extra=None):
        payload = {
            "name": name,
            "limit": limit,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        }
        if extra:
            payload.update(extra)
        return await _asgi_request(
            "POST",
            "/api/budgets",
            payload=payload,
            session_token=account["session_token"],
            csrf_token=account["csrf_token"],
        )

    status_code, _ = await create_budget(
        account_a,
        "Overlap soon",
        today - timedelta(days=1),
        today + timedelta(days=1),
        extra={"user_id": str(account_b["user_id"])},
    )
    assert status_code == 422

    status_code, response = await create_budget(
        account_a,
        "Overlap soon",
        today - timedelta(days=1),
        today + timedelta(days=1),
    )
    assert status_code == 201
    overlap_soon_id = next(
        item["id"] for item in response["budgets"] if item["name"] == "Overlap soon"
    )
    await create_budget(
        account_a,
        "Overlap later",
        today,
        today + timedelta(days=4),
    )
    await create_budget(
        account_a,
        "Upcoming",
        today + timedelta(days=1),
        today + timedelta(days=5),
    )
    await create_budget(
        account_a,
        "Ended",
        today - timedelta(days=5),
        today - timedelta(days=1),
    )
    status_code, b_budgets = await create_budget(
        account_b,
        "B only budget",
        today - timedelta(days=1),
        today + timedelta(days=2),
    )
    assert status_code == 201
    budget_b_id = next(
        item["id"] for item in b_budgets["budgets"] if item["name"] == "B only budget"
    )

    for account, amount in ((account_a, 100), (account_b, 700)):
        status_code, _ = await _asgi_request(
            "POST",
            "/api/spending",
            payload={
                "amount": amount,
                "date": today.isoformat(),
                "category": "Home",
                "description": "Budget period test",
            },
            session_token=account["session_token"],
            csrf_token=account["csrf_token"],
        )
        assert status_code == 201

    status_code, budgets_a = await _asgi_request(
        "GET",
        "/api/budgets",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert {item["name"] for item in budgets_a["budgets"]} == {
        "Overlap soon",
        "Overlap later",
        "Upcoming",
        "Ended",
    }
    soon = next(
        item for item in budgets_a["budgets"] if item["name"] == "Overlap soon"
    )
    later = next(
        item for item in budgets_a["budgets"] if item["name"] == "Overlap later"
    )
    assert (soon["spent"], soon["remaining"]) == (100, 900)
    assert (later["spent"], later["remaining"]) == (100, 900)
    assert [item["name"] for item in budgets_a["budgets"]] == [
        "Overlap soon",
        "Overlap later",
        "Upcoming",
        "Ended",
    ]

    status_code, budgets_b = await _asgi_request(
        "GET",
        "/api/budgets",
        session_token=account_b["session_token"],
    )
    assert status_code == 200
    assert len(budgets_b["budgets"]) == 1
    assert budgets_b["budgets"][0]["spent"] == 700

    for method in ("PUT", "DELETE"):
        status_code, _ = await _asgi_request(
            method,
            f"/api/budgets/{budget_b_id}",
            payload={
                "name": "Tampered",
                "limit": 1,
                "start_date": today.isoformat(),
                "end_date": today.isoformat(),
            }
            if method == "PUT"
            else None,
            session_token=account_a["session_token"],
            csrf_token=account_a["csrf_token"],
        )
        assert status_code == 404

    status_code, updated = await _asgi_request(
        "PUT",
        f"/api/budgets/{overlap_soon_id}",
        payload={
            "name": "Overlap renamed",
            "limit": 2000,
            "start_date": (today - timedelta(days=1)).isoformat(),
            "end_date": (today + timedelta(days=1)).isoformat(),
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 200
    assert next(
        item for item in updated["budgets"] if item["id"] == overlap_soon_id
    )["limit"] == 2000

    status_code, created = await create_budget(
        account_a,
        "Delete budget",
        today + timedelta(days=10),
        today + timedelta(days=12),
    )
    assert status_code == 201
    delete_id = next(
        item["id"]
        for item in created["budgets"]
        if item["name"] == "Delete budget"
    )
    status_code, deleted = await _asgi_request(
        "DELETE",
        f"/api/budgets/{delete_id}",
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 200
    assert all(item["id"] != delete_id for item in deleted["budgets"])


@pytest.mark.asyncio
async def test_savings_withdrawals_transfers_and_tenant_isolation(two_accounts):
    account_a = two_accounts["a"]
    account_b = two_accounts["b"]
    today = datetime.now(timezone.utc).date()

    status_code, _ = await _asgi_request(
        "POST",
        "/api/savings",
        payload={
            "kind": "deposit",
            "amount": 1,
            "date": today.isoformat(),
            "description": "Missing CSRF",
        },
        session_token=account_a["session_token"],
    )
    assert status_code == 403
    start_date = today - timedelta(days=1)
    end_date = today + timedelta(days=3)

    status_code, _ = await _asgi_request(
        "POST",
        "/api/savings",
        payload={
            "kind": "deposit",
            "amount": 5000,
            "date": today.isoformat(),
            "description": "A deposit",
            "user_id": str(account_b["user_id"]),
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 422

    status_code, savings_a = await _asgi_request(
        "POST",
        "/api/savings",
        payload={
            "kind": "deposit",
            "amount": 5000,
            "date": today.isoformat(),
            "description": "A deposit",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    deposit_a_id = savings_a["entries"][0]["id"]
    status_code, _ = await _asgi_request(
        "POST",
        "/api/savings",
        payload={
            "kind": "deposit",
            "amount": 150,
            "date": today.isoformat(),
            "description": "B deposit",
        },
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201

    status_code, savings_a = await _asgi_request(
        "POST",
        "/api/savings",
        payload={
            "kind": "withdrawal",
            "amount": 500,
            "date": today.isoformat(),
            "description": "A withdrawal",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    assert savings_a["balance"] == 4500

    concurrent_withdrawals = await asyncio.gather(
        *[
            _asgi_request(
                "POST",
                "/api/savings",
                payload={
                    "kind": "withdrawal",
                    "amount": 2500,
                    "date": today.isoformat(),
                    "description": "Concurrent withdrawal",
                },
                session_token=account_a["session_token"],
                csrf_token=account_a["csrf_token"],
            )
            for _ in range(2)
        ]
    )
    assert sorted(result[0] for result in concurrent_withdrawals) == [201, 409]

    status_code, temporary = await _asgi_request(
        "POST",
        "/api/savings",
        payload={
            "kind": "deposit",
            "amount": 50,
            "date": today.isoformat(),
            "description": "Temporary deposit",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    temporary_id = temporary["entries"][0]["id"]
    status_code, updated_temporary = await _asgi_request(
        "PUT",
        f"/api/savings/{temporary_id}",
        payload={
            "kind": "deposit",
            "amount": 75,
            "date": today.isoformat(),
            "description": "Updated temporary deposit",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 200
    assert updated_temporary["balance"] == 2075
    status_code, deleted_temporary = await _asgi_request(
        "DELETE",
        f"/api/savings/{temporary_id}",
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 200
    assert deleted_temporary["balance"] == 2000

    status_code, budgets = await _asgi_request(
        "POST",
        "/api/budgets",
        payload={
            "name": "Transfer target",
            "limit": 5000,
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    target_budget = next(
        item for item in budgets["budgets"] if item["name"] == "Transfer target"
    )
    original_dates = (target_budget["start_date"], target_budget["end_date"])
    status_code, transfer_result = await _asgi_request(
        "POST",
        "/api/savings/transfers",
        payload={
            "amount": 1000,
            "budget_id": target_budget["id"],
            "date": today.isoformat(),
            "description": "Fund active budget",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    assert transfer_result["savings"]["balance"] == 1000
    assert transfer_result["savings"]["entries"][0]["kind"] == "budget_transfer"
    updated_budget = next(
        item
        for item in transfer_result["budgets"]["budgets"]
        if item["id"] == target_budget["id"]
    )
    assert updated_budget["limit"] == 6000
    assert (updated_budget["start_date"], updated_budget["end_date"]) == original_dates

    transfer_id = transfer_result["savings"]["entries"][0]["id"]
    for method in ("PUT", "DELETE"):
        status_code, _ = await _asgi_request(
            method,
            f"/api/savings/{transfer_id}",
            payload={
                "kind": "deposit",
                "amount": 1,
                "date": today.isoformat(),
                "description": "Tampered transfer",
            }
            if method == "PUT"
            else None,
            session_token=account_a["session_token"],
            csrf_token=account_a["csrf_token"],
        )
        assert status_code == 409

    status_code, _ = await _asgi_request(
        "POST",
        "/api/savings",
        payload={
            "kind": "withdrawal",
            "amount": 1001,
            "date": today.isoformat(),
            "description": "Overdraw attempt",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 409
    status_code, _ = await _asgi_request(
        "POST",
        "/api/savings/transfers",
        payload={
            "amount": 1001,
            "budget_id": target_budget["id"],
            "date": today.isoformat(),
            "description": "Overdraw attempt",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 422

    status_code, _ = await _asgi_request(
        "DELETE",
        f"/api/savings/{deposit_a_id}",
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 409

    status_code, savings_b = await _asgi_request(
        "GET",
        "/api/savings",
        session_token=account_b["session_token"],
    )
    assert status_code == 200
    assert savings_b["balance"] == 150
    b_entry_id = savings_b["entries"][0]["id"]
    status_code, savings_visible_to_a = await _asgi_request(
        "GET",
        "/api/savings",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert all(entry["id"] != b_entry_id for entry in savings_visible_to_a["entries"])
    for method in ("PUT", "DELETE"):
        status_code, _ = await _asgi_request(
            method,
            f"/api/savings/{b_entry_id}",
            payload={
                "kind": "deposit",
                "amount": 25,
                "date": today.isoformat(),
                "description": "Tampered",
            }
            if method == "PUT"
            else None,
            session_token=account_a["session_token"],
            csrf_token=account_a["csrf_token"],
        )
        assert status_code == 404

    status_code, _ = await _asgi_request(
        "DELETE",
        f"/api/budgets/{target_budget['id']}",
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 409


@pytest.mark.asyncio
async def test_loans_repayments_isolation_and_financial_separation(two_accounts):
    account_a = two_accounts["a"]
    account_b = two_accounts["b"]
    today = datetime.now(timezone.utc).date().isoformat()

    status_code, _ = await _asgi_request(
        "POST",
        "/api/loans",
        payload={
            "kind": "borrowed",
            "lender": "A lender",
            "amount": 1000,
            "date": today,
            "description": "A borrowed",
            "user_id": str(account_b["user_id"]),
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 422

    status_code, created_a = await _asgi_request(
        "POST",
        "/api/loans",
        payload={
            "kind": "borrowed",
            "lender": "A lender",
            "amount": 1000,
            "date": today,
            "description": "A borrowed",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    borrowed_id = created_a["borrowed"]["loans"][0]["id"]
    status_code, created_lent = await _asgi_request(
        "POST",
        "/api/loans",
        payload={
            "kind": "lent",
            "lender": "A recipient",
            "amount": 700,
            "date": today,
            "description": "A lent",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    lent_id = created_lent["lent"]["loans"][0]["id"]
    status_code, updated_lent = await _asgi_request(
        "PUT",
        f"/api/loans/{lent_id}",
        payload={
            "kind": "lent",
            "lender": "A recipient updated",
            "amount": 700,
            "date": today,
            "description": "Updated before repayments",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 200
    assert updated_lent["lent"]["loans"][0]["lender"] == "A recipient updated"

    status_code, temporary_loan = await _asgi_request(
        "POST",
        "/api/loans",
        payload={
            "kind": "borrowed",
            "lender": "Delete without history",
            "amount": 50,
            "date": today,
            "description": "",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    temporary_loan_id = next(
        loan["id"]
        for loan in temporary_loan["borrowed"]["loans"]
        if loan["lender"] == "Delete without history"
    )
    status_code, remaining_loans = await _asgi_request(
        "DELETE",
        f"/api/loans/{temporary_loan_id}",
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 200
    assert all(loan["id"] != temporary_loan_id for loan in remaining_loans["loans"])

    status_code, created_b = await _asgi_request(
        "POST",
        "/api/loans",
        payload={
            "kind": "borrowed",
            "lender": "B lender",
            "amount": 300,
            "date": today,
            "description": "B private",
        },
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201
    loan_b_id = created_b["borrowed"]["loans"][0]["id"]
    status_code, repayment_b = await _asgi_request(
        "POST",
        f"/api/loans/{loan_b_id}/repayments",
        payload={"amount": 25, "date": today, "description": "B repayment"},
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201
    repayment_b_id = repayment_b["borrowed"]["loans"][0]["repayments"][0]["id"]

    status_code, loans_a = await _asgi_request(
        "GET",
        "/api/loans",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert {loan["id"] for loan in loans_a["loans"]} == {borrowed_id, lent_id}
    for method in ("PUT", "DELETE"):
        status_code, _ = await _asgi_request(
            method,
            f"/api/loans/{loan_b_id}",
            payload={
                "kind": "borrowed",
                "lender": "Tampered",
                "amount": 999,
                "date": today,
                "description": "",
            }
            if method == "PUT"
            else None,
            session_token=account_a["session_token"],
            csrf_token=account_a["csrf_token"],
        )
        assert status_code == 404

    status_code, _ = await _asgi_request(
        "GET",
        f"/api/loans/{loan_b_id}/repayments",
        session_token=account_a["session_token"],
    )
    assert status_code == 404
    status_code, _ = await _asgi_request(
        "DELETE",
        f"/api/loans/repayments/{repayment_b_id}",
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 404

    status_code, partial = await _asgi_request(
        "POST",
        f"/api/loans/{borrowed_id}/repayments",
        payload={"amount": 400, "date": today, "description": "Partial"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    assert partial["borrowed"]["loans"][0]["outstanding"] == 600
    status_code, full = await _asgi_request(
        "POST",
        f"/api/loans/{borrowed_id}/repayments",
        payload={"amount": 600, "date": today, "description": "Final"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    assert full["borrowed"]["loans"][0]["outstanding"] == 0
    status_code, repayment_history = await _asgi_request(
        "GET",
        f"/api/loans/{borrowed_id}/repayments",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert sum(item["amount"] for item in repayment_history["repayments"]) == 1000

    status_code, _ = await _asgi_request(
        "POST",
        f"/api/loans/{borrowed_id}/repayments",
        payload={"amount": 1, "date": today, "description": "Overpayment"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 422
    status_code, _ = await _asgi_request(
        "PUT",
        f"/api/loans/{borrowed_id}",
        payload={
            "kind": "lent",
            "lender": "A lender",
            "amount": 1000,
            "date": today,
            "description": "Direction change",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 422
    status_code, _ = await _asgi_request(
        "PUT",
        f"/api/loans/{borrowed_id}",
        payload={
            "kind": "borrowed",
            "lender": "A lender",
            "amount": 999,
            "date": today,
            "description": "Below repaid total",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 422
    status_code, _ = await _asgi_request(
        "DELETE",
        f"/api/loans/{borrowed_id}",
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 409

    status_code, lent_partial = await _asgi_request(
        "POST",
        f"/api/loans/{lent_id}/repayments",
        payload={"amount": 200, "date": today, "description": "Partial return"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    assert lent_partial["lent"]["loans"][0]["outstanding"] == 500
    repayment_to_remove = lent_partial["lent"]["loans"][0]["repayments"][0]["id"]
    status_code, removed = await _asgi_request(
        "DELETE",
        f"/api/loans/repayments/{repayment_to_remove}",
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 200
    assert removed["lent"]["loans"][0]["outstanding"] == 700
    status_code, settled = await _asgi_request(
        "POST",
        f"/api/loans/{lent_id}/repayments",
        payload={"amount": 700, "date": today, "description": "Full return"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    assert settled["lent"]["loans"][0]["outstanding"] == 0
    assert settled["lent"]["total_lent"] == 700
    assert settled["lent"]["total_returned"] == 700

    status_code, concurrent_loan = await _asgi_request(
        "POST",
        "/api/loans",
        payload={
            "kind": "borrowed",
            "lender": "Concurrent repayments",
            "amount": 100,
            "date": today,
            "description": "",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    concurrent_loan_id = next(
        loan["id"]
        for loan in concurrent_loan["borrowed"]["loans"]
        if loan["lender"] == "Concurrent repayments"
    )
    concurrent_repayments = await asyncio.gather(
        *[
            _asgi_request(
                "POST",
                f"/api/loans/{concurrent_loan_id}/repayments",
                payload={"amount": 70, "date": today, "description": "Concurrent"},
                session_token=account_a["session_token"],
                csrf_token=account_a["csrf_token"],
            )
            for _ in range(2)
        ]
    )
    assert sorted(result[0] for result in concurrent_repayments) == [201, 422]
    status_code, loan_state = await _asgi_request(
        "GET",
        "/api/loans",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    concurrent_summary = next(
        loan for loan in loan_state["loans"] if loan["id"] == concurrent_loan_id
    )
    assert concurrent_summary["outstanding"] == 30

    for path in ("/api/spending", "/api/received"):
        status_code, result = await _asgi_request(
            "GET",
            path,
            session_token=account_a["session_token"],
        )
        assert status_code == 200
        assert result["entries"] == []
    status_code, people = await _asgi_request(
        "GET",
        "/api/people",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    person_id = people["people"][0]["id"]
    status_code, ledger = await _asgi_request(
        "GET",
        f"/api/people/{person_id}/entries",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert ledger["entries"] == []


@pytest.mark.asyncio
async def test_journal_crud_daily_uniqueness_and_cross_user_privacy(
    two_accounts,
    monkeypatch,
):
    account_a = two_accounts["a"]
    account_b = two_accounts["b"]
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            fixed_utc = datetime(2026, 12, 2, 23, 30, tzinfo=timezone.utc)
            return fixed_utc.astimezone(tz) if tz is not None else fixed_utc

    monkeypatch.setattr("backend.app.services.journal.datetime", FixedDatetime)
    async with async_session_factory() as session:
        async with session.begin():
            user = await session.get(User, account_a["user_id"])
            user.timezone = "Pacific/Kiritimati"

    entry_date = (datetime.now(timezone.utc).date() - timedelta(days=2)).isoformat()
    payload = {
        "primary_mood": "Happy",
        "feelings": ["Peaceful", "Excited"],
        "journal_text": "I went for a walk and felt grateful.",
    }

    status_code, _ = await _asgi_request("GET", "/api/journal")
    assert status_code == 401
    status_code, _ = await _asgi_request(
        "GET",
        "/api/journal",
        session_token="invalid-session-token",
    )
    assert status_code == 401

    status_code, local_journal = await _asgi_request(
        "GET",
        "/api/journal",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert local_journal["today"]["date"] == "2026-12-03"

    status_code, _ = await _asgi_request(
        "POST",
        f"/api/journal/{entry_date}",
        payload=payload,
        session_token=account_a["session_token"],
    )
    assert status_code == 403

    status_code, _ = await _asgi_request(
        "POST",
        f"/api/journal/{entry_date}",
        payload={**payload, "user_id": str(account_b["user_id"])},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 422

    status_code, journal = await _asgi_request(
        "POST",
        f"/api/journal/{entry_date}",
        payload=payload,
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    assert journal["entries"][0]["primary_mood"] == "Happy"
    assert journal["entries"][0]["feelings"] == ["Peaceful", "Excited"]

    status_code, _ = await _asgi_request(
        "GET",
        f"/api/journal/{entry_date}",
        session_token=account_b["session_token"],
    )
    assert status_code == 404
    status_code, journal_b = await _asgi_request(
        "GET",
        "/api/journal",
        session_token=account_b["session_token"],
    )
    assert status_code == 200
    assert journal_b["entries"] == []

    status_code, _ = await _asgi_request(
        "POST",
        f"/api/journal/{entry_date}",
        payload=payload,
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 409

    updated_payload = {
        "primary_mood": "Peaceful",
        "feelings": ["Happy"],
        "journal_text": "A calm day.",
    }
    status_code, journal = await _asgi_request(
        "PUT",
        f"/api/journal/{entry_date}",
        payload=updated_payload,
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 200
    entry = next(item for item in journal["entries"] if item["entry_date"] == entry_date)
    assert entry["primary_mood"] == "Peaceful"
    assert entry["journal_text"] == "A calm day."
    status_code, _ = await _asgi_request(
        "POST",
        f"/api/journal/{entry_date}/skip",
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 409

    skipped_date = (
        datetime.now(timezone.utc).date() - timedelta(days=1)
    ).isoformat()
    status_code, journal = await _asgi_request(
        "POST",
        f"/api/journal/{skipped_date}/skip",
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 200
    skipped_entry = next(
        item for item in journal["entries"] if item["entry_date"] == skipped_date
    )
    assert skipped_entry["skipped"] is True
    assert skipped_entry["primary_mood"] is None

    status_code, history = await _asgi_request(
        "GET",
        "/api/journal/mood-history",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert [item["entry_date"] for item in history["entries"]] == [entry_date]

    status_code, _ = await _asgi_request(
        "DELETE",
        f"/api/journal/{entry_date}",
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 200
    status_code, _ = await _asgi_request(
        "GET",
        f"/api/journal/{entry_date}",
        session_token=account_a["session_token"],
    )
    assert status_code == 404


@pytest.mark.asyncio
async def test_reports_are_user_scoped_and_exclude_people_and_loan_double_counting(
    two_accounts,
):
    account_a = two_accounts["a"]
    account_b = two_accounts["b"]
    today = datetime.now(timezone.utc).date()
    report_start = today - timedelta(days=6)
    day = today.isoformat()

    status_code, people = await _asgi_request(
        "GET",
        "/api/people",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    person_id = people["people"][0]["id"]

    for amount in (-600, 250):
        status_code, _ = await _asgi_request(
            "POST",
            f"/api/people/{person_id}/entries",
            payload={"amount": amount, "description": "Ledger test"},
            session_token=account_a["session_token"],
            csrf_token=account_a["csrf_token"],
        )
        assert status_code == 201

    status_code, spending = await _asgi_request(
        "POST",
        "/api/spending",
        payload={
            "amount": 100,
            "date": day,
            "category": "Home",
            "description": "Ordinary expense",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    assert spending["total"] == 700

    status_code, _ = await _asgi_request(
        "POST",
        "/api/received",
        payload={"amount": 300, "date": day, "description": "Ordinary received"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201

    loan_ids = []
    for kind, lender, amount in (
        ("borrowed", "Borrower source", 900),
        ("lent", "Recipient", 500),
    ):
        status_code, loans = await _asgi_request(
            "POST",
            "/api/loans",
            payload={
                "kind": kind,
                "lender": lender,
                "amount": amount,
                "date": day,
                "description": "Must remain separate",
            },
            session_token=account_a["session_token"],
            csrf_token=account_a["csrf_token"],
        )
        assert status_code == 201
        group_name = "borrowed" if kind == "borrowed" else "lent"
        loan_ids.append(loans[group_name]["loans"][0]["id"])

    status_code, _ = await _asgi_request(
        "POST",
        f"/api/loans/{loan_ids[0]}/repayments",
        payload={"amount": 100, "date": day, "description": "Partial repayment"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201

    status_code, _ = await _asgi_request(
        "POST",
        "/api/spending",
        payload={
            "amount": 9999,
            "date": day,
            "category": "Health",
            "description": "Other user's private expense",
        },
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201
    status_code, _ = await _asgi_request(
        "POST",
        "/api/received",
        payload={"amount": 8888, "date": day, "description": "Other user's income"},
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201

    report_url = f"/api/reports/custom?start={report_start.isoformat()}&end={day}"
    status_code, report = await _asgi_request(
        "GET",
        report_url,
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert report["period"] == "custom"
    assert report["spending"]["total"] == 700
    assert report["spending"]["count"] == 2
    assert {
        item["category"]: item["amount"] for item in report["spending"]["categories"]
    } == {"Others": 600, "Home": 100}
    assert report["received"] == {"total": 300, "count": 1}
    assert report["people"]["net"] == -350
    assert report["people"]["entries"] == 2
    assert report["loans"]["borrowed"] == {
        "principal": 900,
        "repaid": 100,
        "outstanding": 800,
    }
    assert report["loans"]["lent"] == {
        "principal": 500,
        "repaid": 0,
        "outstanding": 500,
    }

    status_code, weekly = await _asgi_request(
        "GET",
        "/api/reports?period=week&offset=0",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert date.fromisoformat(weekly["start"]).weekday() == 6
    assert weekly["end"] == (
        date.fromisoformat(weekly["start"]) + timedelta(days=6)
    ).isoformat()
    status_code, monthly = await _asgi_request(
        "GET",
        "/api/reports?period=month&offset=0",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert date.fromisoformat(monthly["start"]).day == 1


@pytest.mark.asyncio
async def test_budget_prediction_calculations_and_user_scoping(two_accounts):
    account_a = two_accounts["a"]
    account_b = two_accounts["b"]
    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=6)
    end = today + timedelta(days=7)
    status_code, budgets = await _asgi_request(
        "POST",
        "/api/budgets",
        payload={
            "name": "Prediction budget",
            "limit": 1000,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    budget_id = budgets["budgets"][0]["id"]

    for offset in range(7):
        spending_date = (start + timedelta(days=offset)).isoformat()
        status_code, _ = await _asgi_request(
            "POST",
            "/api/spending",
            payload={
                "amount": 70,
                "date": spending_date,
                "category": "Home",
                "description": "Recent history",
            },
            session_token=account_a["session_token"],
            csrf_token=account_a["csrf_token"],
        )
        assert status_code == 201

    status_code, _ = await _asgi_request(
        "POST",
        "/api/spending",
        payload={
            "amount": 50000,
            "date": today.isoformat(),
            "category": "Health",
            "description": "Different user's history",
        },
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201

    status_code, prediction = await _asgi_request(
        "GET",
        f"/api/predictions/{budget_id}",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert prediction["enough_data"] is True
    assert prediction["history_days"] == 7
    assert prediction["average_daily_spending"] == 70
    assert prediction["weekly_spending"] == 490
    assert prediction["estimated_remaining_budget"] == 510
    assert prediction["next_week"] == 490
    assert prediction["daily_amount_available_until_end"] == 73
    assert prediction["overall"] == "Warning"
    assert prediction["category_patterns"] == [
        {
            "category": "Home",
            "amount": 490,
            "weekly_estimate": 490,
            "share": 100,
        }
    ]
    assert prediction["assumptions"]


@pytest.mark.asyncio
async def test_prediction_insufficient_data_and_private_endpoint_auth(two_accounts):
    account_a = two_accounts["a"]
    account_b = two_accounts["b"]
    today = datetime.now(timezone.utc).date()

    status_code, budgets = await _asgi_request(
        "POST",
        "/api/budgets",
        payload={
            "name": "Empty budget",
            "limit": 500,
            "start_date": today.isoformat(),
            "end_date": (today + timedelta(days=7)).isoformat(),
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    budget_id = budgets["budgets"][0]["id"]

    status_code, _ = await _asgi_request(
        "POST",
        "/api/spending",
        payload={
            "amount": 1500,
            "date": today.isoformat(),
            "category": "Home",
            "description": "Only another user's history",
        },
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201

    status_code, prediction = await _asgi_request(
        "GET",
        f"/api/predictions/{budget_id}",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert prediction["enough_data"] is False
    assert prediction["reason"] == "no_spending_history"
    assert prediction["summary"]

    for target in (
        "/api/journal",
        "/api/reports",
        f"/api/predictions/{budget_id}",
    ):
        status_code, _ = await _asgi_request("GET", target)
        assert status_code == 401
    status_code, _ = await _asgi_request(
        "GET",
        "/api/journal",
        session_token="invalid-session-token",
    )
    assert status_code == 401


@pytest.mark.asyncio
async def test_personal_backup_export_preview_and_additive_restore(two_accounts):
    account_a = two_accounts["a"]
    account_b = two_accounts["b"]
    today = datetime.now(timezone.utc).date().isoformat()

    status_code, _ = await _asgi_request("GET", "/api/backup/export")
    assert status_code == 401
    status_code, people = await _asgi_request(
        "GET",
        "/api/people",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    person_id = people["people"][0]["id"]

    status_code, custom_people = await _asgi_request(
        "POST",
        "/api/people",
        payload={"name": "Backup Custom"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    assert any(person["name"] == "Backup Custom" for person in custom_people["people"])

    status_code, _ = await _asgi_request(
        "POST",
        f"/api/people/{person_id}/entries",
        payload={"amount": -80, "description": "Linked backup expense"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    status_code, _ = await _asgi_request(
        "POST",
        f"/api/people/{person_id}/entries",
        payload={"amount": 35, "description": "Positive ledger entry"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    status_code, _ = await _asgi_request(
        "POST",
        "/api/spending",
        payload={
            "amount": 25,
            "date": today,
            "category": "Home",
            "description": "Ordinary backup expense",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    status_code, _ = await _asgi_request(
        "POST",
        "/api/received",
        payload={"amount": 30, "date": today, "description": "Backup received"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    status_code, budgets = await _asgi_request(
        "POST",
        "/api/budgets",
        payload={
            "name": "Backup budget",
            "limit": 1000,
            "start_date": today,
            "end_date": today,
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    budget_id = budgets["budgets"][0]["id"]
    status_code, _ = await _asgi_request(
        "POST",
        "/api/savings",
        payload={
            "kind": "deposit",
            "amount": 500,
            "date": today,
            "description": "Backup savings deposit",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    status_code, _ = await _asgi_request(
        "POST",
        "/api/savings/transfers",
        payload={
            "amount": 100,
            "budget_id": budget_id,
            "date": today,
            "description": "Backup budget transfer",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    status_code, borrowed = await _asgi_request(
        "POST",
        "/api/loans",
        payload={
            "kind": "borrowed",
            "lender": "Backup lender",
            "amount": 200,
            "date": today,
            "description": "Backup loan",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    loan_id = borrowed["borrowed"]["loans"][0]["id"]
    status_code, _ = await _asgi_request(
        "POST",
        f"/api/loans/{loan_id}/repayments",
        payload={"amount": 50, "date": today, "description": "Backup repayment"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    status_code, _ = await _asgi_request(
        "POST",
        "/api/loans",
        payload={
            "kind": "lent",
            "lender": "Backup recipient",
            "amount": 120,
            "date": today,
            "description": "Backup lent loan",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201
    journal_date = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    status_code, _ = await _asgi_request(
        "POST",
        f"/api/journal/{journal_date}",
        payload={
            "primary_mood": "Happy",
            "feelings": ["Peaceful"],
            "journal_text": "A private entry belonging only to account A.",
        },
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 201

    status_code, _ = await _asgi_request(
        "POST",
        "/api/spending",
        payload={
            "amount": 999,
            "date": today,
            "category": "Health",
            "description": "B private expense",
        },
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201
    status_code, _ = await _asgi_request(
        "POST",
        f"/api/journal/{journal_date}",
        payload={
            "primary_mood": "Sad",
            "feelings": [],
            "journal_text": "Account B private journal content.",
        },
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201
    status_code, b_received = await _asgi_request(
        "POST",
        "/api/received",
        payload={"amount": 70, "date": today, "description": "B restore rollback"},
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201
    b_received_id = b_received["entries"][0]["id"]

    status_code, backup = await _asgi_request(
        "GET",
        "/api/backup/export",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert backup["format"] == "mymoney-personal-backup"
    assert backup["format_version"] == 1
    assert backup["application_version"] == "unreleased"
    assert backup["integrity_hmac"]
    data = backup["data"]
    assert len(data["people"]) == 4
    assert len(data["people_ledger_entries"]) == 2
    assert len(data["spending"]) == 2
    assert len(data["received"]) == 1
    assert len(data["budgets"]) == 1
    assert len(data["savings_entries"]) == 2
    assert len(data["loans"]) == 2
    assert len(data["loan_repayments"]) == 1
    assert len(data["journal_entries"]) == 1
    assert all(
        "user_id" not in record
        for records in data.values()
        for record in records
    )
    serialized_backup = json.dumps(backup)
    assert "Account B private journal content." not in serialized_backup
    assert "B private expense" not in serialized_backup
    forbidden_keys = {
        "password",
        "password_hash",
        "hashed_password",
        "session_token",
        "session_token_hash",
        "verification_code",
        "password_reset_token",
        "rate_limit",
    }

    def all_keys(value):
        if isinstance(value, dict):
            for key, nested in value.items():
                yield key.casefold()
                yield from all_keys(nested)
        elif isinstance(value, list):
            for nested in value:
                yield from all_keys(nested)

    assert forbidden_keys.isdisjoint(set(all_keys(backup)))

    status_code, preview = await _asgi_request(
        "POST",
        "/api/backup/preview",
        payload=backup,
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert preview["total_records"] == sum(preview["records"].values())
    assert preview["will_restore"]["people"] == 0
    assert preview["already_present"]["journal_entries"] == 1
    assert preview["confirmation_phrase"] == "RESTORE MY DATA"

    negative_entry_id = next(
        entry["id"]
        for entry in data["people_ledger_entries"]
        if entry["amount"] < 0
    )
    async with async_session_factory() as session:
        async with session.begin():
            await session.execute(
                delete(Spending).where(
                    Spending.user_id == account_a["user_id"],
                    Spending.source_entry_id == negative_entry_id,
                )
            )

    status_code, preview = await _asgi_request(
        "POST",
        "/api/backup/preview",
        payload=backup,
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert preview["will_restore"]["spending"] == 1

    status_code, restored = await _asgi_request(
        "POST",
        "/api/backup/restore",
        payload=backup,
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
        extra_headers={"X-Backup-Confirmation": "RESTORE MY DATA"},
    )
    assert status_code == 200
    assert restored["restored"]["spending"] == 1
    status_code, spending = await _asgi_request(
        "GET",
        "/api/spending",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    linked = [
        entry
        for entry in spending["entries"]
        if entry["source_entry_id"] == negative_entry_id
    ]
    assert len(linked) == 1
    assert linked[0]["category"] == "Others"
    assert linked[0]["amount"] == 80

    status_code, repeated = await _asgi_request(
        "POST",
        "/api/backup/restore",
        payload=backup,
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
        extra_headers={"X-Backup-Confirmation": "RESTORE MY DATA"},
    )
    assert status_code == 200
    assert repeated["total_restored"] == 0

    status_code, _ = await _asgi_request(
        "POST",
        "/api/backup/restore",
        payload=backup,
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
        extra_headers={"X-Backup-Confirmation": "RESTORE MY DATA"},
    )
    assert status_code == 403
    status_code, journal_b = await _asgi_request(
        "GET",
        "/api/journal",
        session_token=account_b["session_token"],
    )
    assert status_code == 200
    assert [entry["journal_text"] for entry in journal_b["entries"]] == [
        "Account B private journal content."
    ]

    received_id = data["received"][0]["id"]
    status_code, _ = await _asgi_request(
        "PUT",
        f"/api/received/{received_id}",
        payload={"amount": 31, "date": today, "description": "Updated by user"},
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 200
    status_code, _ = await _asgi_request(
        "POST",
        "/api/backup/restore",
        payload=backup,
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
        extra_headers={"X-Backup-Confirmation": "RESTORE MY DATA"},
    )
    assert status_code == 409
    status_code, current_received = await _asgi_request(
        "GET",
        "/api/received",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert current_received["entries"][0]["amount"] == 31


@pytest.mark.asyncio
async def test_backup_validation_confirmation_and_rollback(two_accounts):
    account_a = two_accounts["a"]
    account_b = two_accounts["b"]
    today = datetime.now(timezone.utc).date().isoformat()

    status_code, backup = await _asgi_request(
        "GET",
        "/api/backup/export",
        session_token=account_a["session_token"],
    )
    assert status_code == 200

    for target in (
        "/api/backup/export",
        "/api/backup/preview",
        "/api/backup/restore",
    ):
        status_code, _ = await _asgi_request("GET" if target.endswith("export") else "POST", target)
        assert status_code == 401

    status_code, _ = await _asgi_request(
        "POST",
        "/api/backup/restore",
        payload=backup,
        session_token=account_a["session_token"],
        extra_headers={"X-Backup-Confirmation": "RESTORE MY DATA"},
    )
    assert status_code == 403

    status_code, _ = await _asgi_request(
        "POST",
        "/api/backup/restore",
        payload=backup,
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 400

    for bad_body, extra_headers, expected_status in (
        (b"{", {}, 422),
        (
            json.dumps({**backup, "format_version": 2}).encode("utf-8"),
            {},
            422,
        ),
        (
            json.dumps({**backup, "user_id": str(account_b["user_id"])}).encode(
                "utf-8"
            ),
            {},
            422,
        ),
        (b"{}", {"Content-Length": str(5 * 1024 * 1024 + 1)}, 413),
    ):
        status_code, _ = await _asgi_request(
            "POST",
            "/api/backup/preview",
            raw_body=bad_body,
            session_token=account_a["session_token"],
            extra_headers=extra_headers,
        )
        assert status_code == expected_status

    status_code, b_received = await _asgi_request(
        "POST",
        "/api/received",
        payload={"amount": 70, "date": today, "description": "ID conflict"},
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 201
    collision_id = b_received["entries"][0]["id"]

    changed_backup = dict(backup)
    changed_data = dict(backup["data"])
    changed_data["people"] = [
        *backup["data"]["people"],
        {
            "id": 9_000_000_000_000_000_000,
            "name": "Rollback New Person",
            "sort_order": 99,
            "is_archived": False,
        },
    ]
    changed_data["received"] = [
        *backup["data"]["received"],
        {
            "id": collision_id,
            "amount": 70,
            "date": today,
            "description": "Collides with another account's row",
        },
    ]
    changed_backup["data"] = changed_data
    sealed = seal_personal_backup(
        account_a["user_id"],
        PersonalBackup.model_validate(changed_backup),
    )
    status_code, _ = await _asgi_request(
        "POST",
        "/api/backup/restore",
        payload=sealed.model_dump(mode="json"),
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
        extra_headers={"X-Backup-Confirmation": "RESTORE MY DATA"},
    )
    assert status_code == 409
    status_code, people_a = await _asgi_request(
        "GET",
        "/api/people",
        session_token=account_a["session_token"],
    )
    assert status_code == 200
    assert all(person["name"] != "Rollback New Person" for person in people_a["people"])


@pytest.mark.asyncio
async def test_demo_workspaces_are_isolated_expire_and_cleanup(two_accounts):
    async with async_session_factory() as session:
        demo_a = await create_demo_workspace(session)
    async with async_session_factory() as session:
        demo_b = await create_demo_workspace(session)

    assert demo_a.user_id != demo_b.user_id
    csrf_a = generate_csrf_token(demo_a.session_token)

    status_a, seeded_a = await _asgi_request(
        "GET",
        "/api/spending",
        demo_session_token=demo_a.session_token,
    )
    status_b, seeded_b = await _asgi_request(
        "GET",
        "/api/spending",
        demo_session_token=demo_b.session_token,
    )
    assert status_a == status_b == 200
    assert seeded_a["entries"] and seeded_b["entries"]

    status_code, _ = await _asgi_request(
        "POST",
        "/api/spending",
        payload={
            "amount": 77,
            "date": "2026-12-01",
            "category": "Others",
            "description": "private demo A marker",
        },
        demo_session_token=demo_a.session_token,
        csrf_token=csrf_a,
    )
    assert status_code == 201

    _, rows_a = await _asgi_request(
        "GET",
        "/api/spending",
        demo_session_token=demo_a.session_token,
    )
    _, rows_b = await _asgi_request(
        "GET",
        "/api/spending",
        demo_session_token=demo_b.session_token,
    )
    _, registered_rows = await _asgi_request(
        "GET",
        "/api/spending",
        session_token=two_accounts["a"]["session_token"],
    )
    assert any(row["description"] == "private demo A marker" for row in rows_a["entries"])
    assert not any(row["description"] == "private demo A marker" for row in rows_b["entries"])
    assert not any(
        row["description"] == "private demo A marker"
        for row in registered_rows["entries"]
    )

    async with async_session_factory() as session:
        async with session.begin():
            workspace_a = await session.get(DemoWorkspace, demo_a.user_id)
            expired_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            workspace_a.last_active_at = expired_at - timedelta(days=1)
            workspace_a.expires_at = expired_at
    status_code, _ = await _asgi_request(
        "GET",
        "/api/spending",
        demo_session_token=demo_a.session_token,
    )
    assert status_code == 401

    async with async_session_factory() as session:
        async with session.begin():
            workspace_b = await session.get(DemoWorkspace, demo_b.user_id)
            expired_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            workspace_b.last_active_at = expired_at - timedelta(days=1)
            workspace_b.expires_at = expired_at
    async with async_session_factory() as session:
        deleted = await cleanup_expired_demo_workspaces(session)
        assert deleted >= 1
        assert await session.get(User, demo_a.user_id) is None
        assert await session.get(User, demo_b.user_id) is None


@pytest.mark.asyncio
async def test_statement_import_deduplicates_and_is_user_bound(two_accounts):
    account_a = two_accounts["a"]
    account_b = two_accounts["b"]
    pdf_bytes = _synthetic_statement_pdf()
    boundary = "mymoney-synthetic-pdf-boundary"
    multipart_body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="statement.pdf"\r\n'
        "Content-Type: application/pdf\r\n\r\n"
    ).encode("ascii") + pdf_bytes + f"\r\n--{boundary}--\r\n".encode("ascii")
    status_code, preview = await _asgi_request(
        "POST",
        "/api/statement-import/preview",
        raw_body=multipart_body,
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
        extra_headers={"content-type": f"multipart/form-data; boundary={boundary}"},
    )
    assert status_code == 200
    assert len(preview["transactions"]) == 1
    extracted = preview["transactions"][0]
    assert extracted["description"] == "Grocery Market"
    assert extracted["amount"] == 50
    assert extracted["category"] == "Home"
    payload = {
        "statement_id": preview["statement_id"],
        "transactions": [
            {
                key: extracted[key]
                for key in ("source_index", "date", "description", "amount", "category")
            }
        ],
    }

    status_code, first = await _asgi_request(
        "POST",
        "/api/statement-import/import",
        payload=payload,
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 200
    assert (first["imported"], first["duplicates_skipped"]) == (1, 0)
    status_code, repeated = await _asgi_request(
        "POST",
        "/api/statement-import/import",
        payload=payload,
        session_token=account_a["session_token"],
        csrf_token=account_a["csrf_token"],
    )
    assert status_code == 200
    assert (repeated["imported"], repeated["duplicates_skipped"]) == (0, 1)

    async with async_session_factory() as session:
        persisted = await session.scalar(
            select(func.count(Spending.id)).where(
                Spending.user_id == account_a["user_id"],
                Spending.description == "Grocery Market",
                Spending.amount == 50,
                Spending.date == date(2026, 12, 1),
            )
        )
        assert persisted == 1

    status_code, _ = await _asgi_request(
        "POST",
        "/api/statement-import/import",
        payload=payload,
        session_token=account_b["session_token"],
        csrf_token=account_b["csrf_token"],
    )
    assert status_code == 403
