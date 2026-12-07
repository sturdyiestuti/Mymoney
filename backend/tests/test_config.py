"""OTP secret and database-target checks. These tests do not open a connection."""

from configparser import ConfigParser
from urllib.parse import unquote, urlsplit

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from backend.app.core.config import (
    REQUIRED_TEST_DB,
    ConfigurationError,
    Settings,
    escape_config_value,
    get_pgpass_password,
)
from backend.app.core.security import compute_otp_hmac
from backend.tests.conftest import ROOT

VALID_SECRET = "unit-test-otp-secret-value-32chars"


def _postgres_url(host: str = "localhost", port: int | str = 5432, database: str = REQUIRED_TEST_DB, password: str = "pw") -> str:
    return f"postgresql+asyncpg://postgres:{password}@{host}:{port}/{database}"


def test_missing_otp_secret_fails_without_revealing_a_value():
    with pytest.raises(ConfigurationError) as exc_info:
        Settings().get_otp_hmac_secret()
    message = str(exc_info.value)
    assert "OTP_HMAC_SECRET" in message
    assert "unit-test" not in message


def test_short_otp_secret_is_rejected_without_echoing_it(monkeypatch):
    supplied = "too-short-to-use"
    monkeypatch.setenv("OTP_HMAC_SECRET", supplied)
    with pytest.raises(ConfigurationError) as exc_info:
        compute_otp_hmac("user-1", "123456")
    assert supplied not in str(exc_info.value)


def test_otp_secret_has_no_source_fallback():
    source = (ROOT / "backend" / "app" / "core" / "config.py").read_text(encoding="utf-8")
    assert 'os.environ.get("OTP_HMAC_SECRET",' not in source
    assert "change-in-prod" not in source


def test_valid_otp_secret_produces_hmac_without_including_the_secret(monkeypatch):
    monkeypatch.setenv("OTP_HMAC_SECRET", VALID_SECRET)
    digest = compute_otp_hmac("user-1", "123456")
    assert digest != VALID_SECRET
    assert VALID_SECRET not in digest
    assert len(digest) == 64
    assert digest.isalnum()


def test_valid_database_targets(monkeypatch):
    monkeypatch.setenv("MYMONEY_TEST_PG_PASSWORD", "pw")
    for host in ("localhost", "127.0.0.1", "::1"):
        monkeypatch.setenv("POSTGRES_HOST", host)
        url = Settings().get_verified_test_db_url()
        parsed = urlsplit(url)
        assert parsed.scheme == "postgresql+asyncpg"
        assert parsed.hostname == host
        assert parsed.port == 5432
        assert parsed.path == f"/{REQUIRED_TEST_DB}"
        assert "sqlite" not in url


def test_rejects_sqlite_and_other_drivers():
    rejected = (
        "sqlite:///mymoney_test_pg",
        "sqlite+pysqlite:///mymoney.db",
        "postgresql+sqlite://localhost:5432/mymoney_test_pg",
        "postgresql://postgres:pw@localhost:5432/mymoney_test_pg",
        "mysql+pymysql://postgres:pw@localhost:5432/mymoney_test_pg",
        "",
    )
    for url in rejected:
        with pytest.raises(ConfigurationError) as exc_info:
            Settings.validate_safety(url)
        if url:
            assert url not in str(exc_info.value)
        assert "pw" not in str(exc_info.value)


def test_missing_url_does_not_fall_back_to_sqlite(monkeypatch):
    monkeypatch.delenv("MYMONEY_TEST_DB_URL", raising=False)
    url = Settings().get_verified_test_db_url()
    assert url.startswith("postgresql+asyncpg://")
    assert url.endswith("/mymoney_test_pg")
    assert "sqlite" not in url.lower()


def test_rejects_unexpected_host_without_echoing_credentials():
    password = "super-secret-db-password"
    url = _postgres_url(host="db.example.com", password=password)
    with pytest.raises(ConfigurationError) as exc_info:
        Settings.validate_safety(url)
    message = str(exc_info.value)
    assert password not in message
    assert url not in message
    assert "localhost" in message


def test_rejects_unexpected_port():
    with pytest.raises(ConfigurationError):
        Settings.validate_safety(_postgres_url(port=5433))
    with pytest.raises(ConfigurationError):
        Settings.validate_safety(
            "postgresql+asyncpg://postgres:pw@localhost/mymoney_test_pg"
        )


def test_rejects_unexpected_port_from_environment(monkeypatch):
    monkeypatch.setenv("POSTGRES_PORT", "5433")
    with pytest.raises(ConfigurationError) as exc_info:
        Settings().get_verified_test_db_url()
    assert "unit-test-password" not in str(exc_info.value)
    assert "5432" in str(exc_info.value)


def test_rejects_wrong_database_name():
    with pytest.raises(ConfigurationError) as exc_info:
        Settings.validate_safety(_postgres_url(database="postgres"))
    assert "mymoney_test_pg" in str(exc_info.value)
    assert "postgres:pw" not in str(exc_info.value)


def test_encodes_credentials_and_keeps_them_out_of_repr(monkeypatch):
    password = "p@ss word/+:"
    monkeypatch.setenv("POSTGRES_USER", "money user")
    monkeypatch.setenv("MYMONEY_TEST_PG_PASSWORD", password)
    settings = Settings()
    url = settings.get_verified_test_db_url()
    parsed = urlsplit(url)

    assert unquote(parsed.username) == "money user"
    assert unquote(parsed.password) == password
    assert parsed.hostname == "localhost"
    assert parsed.port == 5432
    assert parsed.path == "/mymoney_test_pg"
    assert password not in url
    assert "money user" not in url
    assert password not in repr(settings)
    assert password not in " ".join(str(value) for value in vars(settings).values())


def test_password_containing_sqlite_text_is_not_treated_as_sqlite(monkeypatch):
    monkeypatch.setenv("MYMONEY_TEST_PG_PASSWORD", "not-a-sqlite-driver")
    url = Settings().get_verified_test_db_url()
    Settings.validate_safety(url)
    assert urlsplit(url).scheme == "postgresql+asyncpg"


def test_sync_driver_flag_is_rejected():
    with pytest.raises(ConfigurationError):
        Settings().get_verified_test_db_url(async_driver=False)


def test_pgpass_selects_only_the_test_database(tmp_path):
    other_password = "other-database-password"
    selected_password = "selected-test-password"
    pgpass = tmp_path / "pgpass.conf"
    pgpass.write_text(
        "\n".join([
            f"db.example.com:5432:{REQUIRED_TEST_DB}:postgres:remote-password",
            f"localhost:5432:postgres:postgres:{other_password}",
            f"localhost:5432:{REQUIRED_TEST_DB}:postgres:sec\\:ret",
            f"localhost:5432:*:postgres:{selected_password}",
        ]) + "\n",
        encoding="utf-8",
    )
    assert get_pgpass_password(pgpass_path=pgpass) == "sec:ret"
    assert get_pgpass_password(database="postgres", pgpass_path=pgpass) is None
    assert get_pgpass_password(host="db.example.com", pgpass_path=pgpass) is None
    assert other_password != get_pgpass_password(pgpass_path=pgpass)


def test_pgpass_is_used_only_when_environment_password_is_absent(monkeypatch):
    monkeypatch.delenv("MYMONEY_TEST_PG_PASSWORD", raising=False)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)

    def fake_pgpass(user, host, port):
        assert user == "postgres"
        assert host == "localhost"
        assert port == 5432
        return "pgpass-only-password"

    monkeypatch.setattr("backend.app.core.config.get_pgpass_password", fake_pgpass)
    url = Settings().get_verified_test_db_url()
    assert urlsplit(url).password == "pgpass-only-password"
    assert "pgpass-only-password" not in repr(Settings())


def test_environment_password_does_not_read_pgpass(monkeypatch):
    monkeypatch.setenv("MYMONEY_TEST_PG_PASSWORD", "unit-test-password")

    def fail_if_called(*args, **kwargs):
        raise AssertionError("pgpass was read even though an environment password was set")

    monkeypatch.setattr("backend.app.core.config.get_pgpass_password", fail_if_called)
    url = Settings().get_verified_test_db_url()
    assert urlsplit(url).password == "unit-test-password"


def test_configparser_escapes_encoded_credentials():
    password_url = "postgresql+asyncpg://postgres:p%40ss@localhost:5432/mymoney_test_pg"
    parser = ConfigParser()
    parser.add_section("alembic")
    parser.set("alembic", "sqlalchemy.url", escape_config_value(password_url))
    assert parser.get("alembic", "sqlalchemy.url") == password_url


def test_alembic_configuration_loads_without_connecting():
    config = Config(str(ROOT / "backend" / "alembic.ini"))
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == ["0005_user_journal_entries"]
    source = (ROOT / "backend" / "alembic" / "env.py").read_text(encoding="utf-8")
    assert "get_verified_test_db_url" in source
    assert "escape_config_value" in source
    assert "sqlite" not in source.lower()
