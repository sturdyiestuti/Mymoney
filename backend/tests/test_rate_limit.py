"""Database-free tests for persistent authentication rate limiting."""

import asyncio
import importlib.util
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import Column

from backend.app.core.config import ConfigurationError
from backend.app.models import AuthRateLimitEvent
from backend.app.services.rate_limit import (
    LOGIN_IDENTIFIER_SCOPE,
    LOGIN_IP_SCOPE,
    PASSWORD_RESET_REQUEST_EMAIL_SCOPE,
    PASSWORD_RESET_REQUEST_IP_SCOPE,
    PASSWORD_RESET_SUBMIT_EMAIL_SCOPE,
    PASSWORD_RESET_SUBMIT_IP_SCOPE,
    REGISTRATION_SCOPE,
    VERIFICATION_EMAIL_SCOPE,
    PersistentRateLimiter,
    RateLimitExceeded,
    RateLimitPolicy,
    RateLimitSubjectError,
    direct_client_ip,
    fingerprint_subject,
    rolling_window_start,
)

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "0002_auth_rate_limit_events.py"
)
TEST_SECRET = "test-rate-limit-secret-with-at-least-32-characters"


@dataclass
class StoredEvent:
    scope: str
    subject_hash: str
    created_at: datetime


class _Result:
    def __init__(self, value=None, rows=None):
        self.value = value
        self.rows = rows or []

    def scalar_one(self):
        return self.value

    def one(self):
        return self.value

    def fetchall(self):
        return self.rows


class _Store:
    def __init__(self, now: datetime):
        self.now = now
        self.events: list[StoredEvent] = []
        self.locks: dict[int, asyncio.Lock] = {}


class _Transaction:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        for lock in self.session.held_locks:
            lock.release()
        self.session.held_locks.clear()
        return False


class _Session:
    def __init__(self, store: _Store):
        self.store = store
        self.pending: list[AuthRateLimitEvent] = []
        self.held_locks: list[asyncio.Lock] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False

    def begin(self):
        return _Transaction(self)

    async def execute(self, statement, parameters=None):
        query = str(statement)
        parameters = parameters or {}
        if "SET TRANSACTION ISOLATION LEVEL READ COMMITTED" in query:
            return _Result()
        if "pg_advisory_xact_lock" in query:
            lock = self.store.locks.setdefault(
                parameters["lock_key"], asyncio.Lock()
            )
            await lock.acquire()
            self.held_locks.append(lock)
            return _Result()
        if "clock_timestamp()" in query:
            return _Result(self.store.now)
        if "SELECT COUNT(*), MIN(created_at), MAX(created_at)" in query:
            matched = [
                event
                for event in self.store.events
                if event.scope == parameters["scope"]
                and event.subject_hash == parameters["subject_hash"]
                and event.created_at > parameters["window_start"]
            ]
            created_times = [event.created_at for event in matched]
            return _Result(
                (
                    len(matched),
                    min(created_times) if created_times else None,
                    max(created_times) if created_times else None,
                )
            )
        if "DELETE FROM auth_rate_limit_events" in query:
            expired = sorted(
                (
                    event
                    for event in self.store.events
                    if event.created_at < parameters["cutoff"]
                ),
                key=lambda event: event.created_at,
            )[: parameters["batch_size"]]
            self.store.events = [
                event for event in self.store.events if event not in expired
            ]
            return _Result(rows=[(event.subject_hash,) for event in expired])
        raise AssertionError(f"Unexpected rate-limit SQL: {query}")

    def add(self, event: AuthRateLimitEvent):
        self.pending.append(event)

    async def flush(self):
        self.store.events.extend(
            StoredEvent(
                scope=event.scope,
                subject_hash=event.subject_hash,
                created_at=self.store.now,
            )
            for event in self.pending
        )
        self.pending.clear()


class _SessionFactory:
    def __init__(self, store: _Store):
        self.store = store

    def __call__(self):
        return _Session(self.store)


def _limiter(now: datetime | None = None):
    store = _Store(now or datetime(2026, 1, 1, tzinfo=timezone.utc))
    limiter = PersistentRateLimiter(
        session_factory=_SessionFactory(store),
        secret_provider=lambda: TEST_SECRET,
    )
    return limiter, store


def test_fingerprints_are_hmac_pseudonyms_and_scope_separated():
    email_hash = fingerprint_subject(
        VERIFICATION_EMAIL_SCOPE,
        " User@Example.com ",
        secret=TEST_SECRET,
    )
    assert email_hash == fingerprint_subject(
        VERIFICATION_EMAIL_SCOPE,
        "user@example.com",
        secret=TEST_SECRET,
    )
    ip_hash = fingerprint_subject(
        REGISTRATION_SCOPE,
        "192.0.2.1",
        secret=TEST_SECRET,
    )
    assert email_hash != ip_hash
    assert len(email_hash) == 64
    assert "user@example.com" not in email_hash

    first_ip_hash = fingerprint_subject(
        REGISTRATION_SCOPE,
        "2001:0db8:0:0:0:0:0:1",
        secret=TEST_SECRET,
    )
    normalized_ip_hash = fingerprint_subject(
        REGISTRATION_SCOPE,
        "2001:db8::1",
        secret=TEST_SECRET,
    )
    assert first_ip_hash == normalized_ip_hash
    assert "2001:db8::1" not in first_ip_hash


def test_login_rate_limit_subjects_normalize_without_storing_plaintext():
    first_identifier = fingerprint_subject(
        LOGIN_IDENTIFIER_SCOPE,
        " User_Name ",
        secret=TEST_SECRET,
    )
    normalized_identifier = fingerprint_subject(
        LOGIN_IDENTIFIER_SCOPE,
        "user_name",
        secret=TEST_SECRET,
    )
    first_ip = fingerprint_subject(
        LOGIN_IP_SCOPE,
        "192.0.2.10",
        secret=TEST_SECRET,
    )
    mapped_ip = fingerprint_subject(
        LOGIN_IP_SCOPE,
        "::ffff:192.0.2.10",
        secret=TEST_SECRET,
    )

    assert first_identifier == normalized_identifier
    assert "user_name" not in first_identifier
    assert first_ip == mapped_ip
    assert "192.0.2.10" not in first_ip


def test_password_reset_rate_limit_subjects_are_normalized_and_pseudonymous():
    email_scopes = (
        PASSWORD_RESET_REQUEST_EMAIL_SCOPE,
        PASSWORD_RESET_SUBMIT_EMAIL_SCOPE,
    )
    ip_scopes = (
        PASSWORD_RESET_REQUEST_IP_SCOPE,
        PASSWORD_RESET_SUBMIT_IP_SCOPE,
    )
    for scope in email_scopes:
        fingerprint = fingerprint_subject(
            scope,
            " User@Example.com ",
            secret=TEST_SECRET,
        )
        assert fingerprint == fingerprint_subject(
            scope,
            "user@example.com",
            secret=TEST_SECRET,
        )
        assert "user@example.com" not in fingerprint

    for scope in ip_scopes:
        fingerprint = fingerprint_subject(
            scope,
            "192.0.2.20",
            secret=TEST_SECRET,
        )
        assert fingerprint == fingerprint_subject(
            scope,
            "::ffff:192.0.2.20",
            secret=TEST_SECRET,
        )
        assert "192.0.2.20" not in fingerprint


def test_direct_client_ip_ignores_forwarded_headers():
    request = SimpleNamespace(
        client=SimpleNamespace(host="192.0.2.10"),
        headers={"x-forwarded-for": "198.51.100.99"},
    )
    assert direct_client_ip(request) == "192.0.2.10"

    with pytest.raises(RateLimitSubjectError):
        direct_client_ip(SimpleNamespace(client=None))


def test_rolling_window_cutoff_uses_aware_utc_time():
    now = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=5, minutes=45)))
    assert rolling_window_start(now, timedelta(hours=1)) == datetime(
        2026, 1, 1, 5, 15, tzinfo=timezone.utc
    )

    with pytest.raises(ValueError, match="timezone-aware"):
        rolling_window_start(datetime(2026, 1, 1), timedelta(hours=1))


@pytest.mark.asyncio
async def test_verification_email_cooldown_and_daily_send_limit():
    limiter, store = _limiter()
    policy = RateLimitPolicy(
        max_requests=5,
        window=timedelta(days=1),
        cooldown=timedelta(seconds=60),
    )
    await limiter.check_and_record(VERIFICATION_EMAIL_SCOPE, "a@example.com", policy)
    store.now += timedelta(seconds=59)
    with pytest.raises(RateLimitExceeded) as error:
        await limiter.check_and_record(
            VERIFICATION_EMAIL_SCOPE, "a@example.com", policy
        )
    assert error.value.retry_after_seconds == 1

    store.now += timedelta(seconds=1)
    for _ in range(4):
        await limiter.check_and_record(
            VERIFICATION_EMAIL_SCOPE, "a@example.com", policy
        )
        store.now += timedelta(seconds=60)

    with pytest.raises(RateLimitExceeded):
        await limiter.check_and_record(
            VERIFICATION_EMAIL_SCOPE, "a@example.com", policy
        )
    assert len(store.events) == 5


@pytest.mark.asyncio
async def test_request_limit_uses_a_rolling_window():
    limiter, store = _limiter()
    policy = RateLimitPolicy(max_requests=2, window=timedelta(hours=1))
    await limiter.check_and_record(REGISTRATION_SCOPE, "192.0.2.1", policy)
    store.now += timedelta(minutes=59)
    await limiter.check_and_record(REGISTRATION_SCOPE, "192.0.2.1", policy)

    store.now += timedelta(minutes=2)
    await limiter.check_and_record(REGISTRATION_SCOPE, "192.0.2.1", policy)
    with pytest.raises(RateLimitExceeded):
        await limiter.check_and_record(REGISTRATION_SCOPE, "192.0.2.1", policy)
    assert len(store.events) == 3


@pytest.mark.asyncio
async def test_concurrent_requests_are_serialized_and_only_limit_is_recorded():
    limiter, store = _limiter()
    policy = RateLimitPolicy(max_requests=1, window=timedelta(hours=1))

    async def submit():
        try:
            await limiter.check_and_record(REGISTRATION_SCOPE, "192.0.2.5", policy)
        except RateLimitExceeded:
            return "limited"
        return "allowed"

    outcomes = await asyncio.gather(submit(), submit())
    assert sorted(outcomes) == ["allowed", "limited"]
    assert len(store.events) == 1


@pytest.mark.asyncio
async def test_missing_secret_fails_before_database_access():
    def forbidden_session_factory():
        raise AssertionError("Database session must not be opened without the secret.")

    limiter = PersistentRateLimiter(
        session_factory=forbidden_session_factory,
        secret_provider=lambda: None,
    )
    with pytest.raises(ConfigurationError, match="HMAC secret"):
        await limiter.check_and_record(
            REGISTRATION_SCOPE,
            "192.0.2.1",
            RateLimitPolicy(10, timedelta(hours=1)),
        )


@pytest.mark.asyncio
async def test_cleanup_deletes_expired_events_in_bounded_batches():
    limiter, store = _limiter()
    store.events.extend(
        StoredEvent(
            scope=REGISTRATION_SCOPE,
            subject_hash=f"{index:064x}",
            created_at=store.now - timedelta(days=offset),
        )
        for index, offset in enumerate((4, 3, 2), start=1)
    )
    removed = await limiter.cleanup_expired(
        retention=timedelta(days=1),
        batch_size=2,
    )
    assert removed == 2
    assert len(store.events) == 1


def test_model_and_additive_migration_are_consistent(monkeypatch):
    class Recorder:
        def __init__(self):
            self.columns = None
            self.indexes = []
            self.constraints = []
            self.dropped = []

        def create_table(self, name, *columns, **kwargs):
            assert name == "auth_rate_limit_events"
            self.columns = tuple(column for column in columns if isinstance(column, Column))
            self.constraints = tuple(
                constraint for constraint in columns if not isinstance(constraint, Column)
            )

        def create_index(self, name, table_name, columns, **kwargs):
            self.indexes.append((name, table_name, columns, kwargs))

        def drop_index(self, name, table_name=None):
            self.dropped.append(("index", name, table_name))

        def drop_table(self, name):
            self.dropped.append(("table", name, None))

    spec = importlib.util.spec_from_file_location(
        "mymoney_auth_rate_limit_migration",
        MIGRATION_PATH,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    recorder = Recorder()
    monkeypatch.setattr(migration, "op", recorder)
    migration.upgrade()

    model_table = AuthRateLimitEvent.__table__
    assert [column.name for column in recorder.columns] == [
        column.name for column in model_table.columns
    ]
    assert recorder.columns[0].primary_key
    assert recorder.columns[2].type.length == model_table.c.subject_hash.type.length == 64
    assert model_table.c.created_at.type.timezone is True
    model_indexes = {
        index.name: tuple(expression.name for expression in index.expressions)
        for index in model_table.indexes
    }
    migration_indexes = {
        name: tuple(columns)
        for name, table_name, columns, kwargs in recorder.indexes
    }
    assert model_indexes == migration_indexes
    assert {
        (constraint.name, str(constraint.sqltext))
        for constraint in model_table.constraints
        if hasattr(constraint, "sqltext")
    } == {
        (constraint.name, str(constraint.sqltext))
        for constraint in recorder.constraints
        if hasattr(constraint, "sqltext")
    }
    migration.downgrade()
    assert recorder.dropped == [
        ("index", "idx_auth_rate_events_created", "auth_rate_limit_events"),
        (
            "index",
            "idx_auth_rate_events_scope_subject_created",
            "auth_rate_limit_events",
        ),
        ("table", "auth_rate_limit_events", None),
    ]


def test_rate_limit_model_stores_no_raw_subjects_or_financial_foreign_keys():
    table = AuthRateLimitEvent.__table__
    assert set(table.columns.keys()) == {
        "id",
        "scope",
        "subject_hash",
        "created_at",
    }
    assert table.c.subject_hash.type.length == 64
    assert table.c.created_at.type.timezone is True
    assert not table.foreign_keys
