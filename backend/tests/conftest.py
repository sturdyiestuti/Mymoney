"""Stage 1 tests stay inside this process and never open a database connection."""

import os
import sys
from pathlib import Path

import asyncpg
import pytest

os.environ["APP_ENV"] = "test"

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _refuse_postgres_connection(*args, **kwargs):
    raise AssertionError("Unit tests must not connect to PostgreSQL")


RUN_PG_INTEGRATION = os.environ.get("MYMONEY_RUN_PG_INTEGRATION") == "1"
if not RUN_PG_INTEGRATION:
    asyncpg.connect = _refuse_postgres_connection


@pytest.fixture(autouse=True)
def isolated_test_environment(monkeypatch):
    """Give every test a local target and no OTP secret unless that test sets one."""
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("POSTGRES_HOST", "localhost")
    monkeypatch.setenv("POSTGRES_PORT", "5432")
    monkeypatch.setenv("POSTGRES_USER", "postgres")
    if not RUN_PG_INTEGRATION:
        monkeypatch.setenv("MYMONEY_TEST_PG_PASSWORD", "unit-test-password")
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.delenv("MYMONEY_TEST_DB_URL", raising=False)
    monkeypatch.delenv("OTP_HMAC_SECRET", raising=False)
