"""OTP secret and database-target checks. These tests do not open a connection."""

from configparser import ConfigParser
import ssl
from urllib.parse import unquote, urlsplit

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from backend.app.core.config import (
    APP_ENVIRONMENT_ENV,
    PRODUCTION_DATABASE_URL_ENV,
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


def _set_production_environment(monkeypatch, database_url=None):
    monkeypatch.setenv(APP_ENVIRONMENT_ENV, "production")
    monkeypatch.setenv(
        PRODUCTION_DATABASE_URL_ENV,
        database_url or (
            "postgresql://test-only-user:test-only-password@"
            "db.example.test:5432/mymoney_prod?sslmode=require"
        ),
    )
    monkeypatch.setenv("OTP_HMAC_SECRET", "test-only-otp-secret-" + "a" * 32)
    monkeypatch.setenv(
        "AUTH_RATE_LIMIT_HMAC_SECRET",
        "test-only-rate-secret-" + "b" * 32,
    )
    monkeypatch.setenv(
        "AUTH_CSRF_HMAC_SECRET",
        "test-only-csrf-secret-" + "c" * 32,
    )
    monkeypatch.setenv("RESEND_API_KEY", "test-only-email-key")
    monkeypatch.setenv("RESEND_FROM_EMAIL", "MyMoney Test <noreply@example.test>")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "true")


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


def test_application_environment_must_be_explicit(monkeypatch):
    monkeypatch.delenv(APP_ENVIRONMENT_ENV, raising=False)
    with pytest.raises(ConfigurationError) as exc_info:
        Settings().get_database_configuration()
    assert APP_ENVIRONMENT_ENV in str(exc_info.value)


def test_unknown_application_environment_is_rejected(monkeypatch):
    monkeypatch.setenv(APP_ENVIRONMENT_ENV, "staging")
    with pytest.raises(ConfigurationError):
        Settings().get_database_configuration()


def test_test_database_configuration_preserves_the_local_test_target(monkeypatch):
    monkeypatch.setenv(APP_ENVIRONMENT_ENV, "test")
    monkeypatch.setenv("MYMONEY_TEST_PG_PASSWORD", "test-only-password")

    configuration = Settings().get_database_configuration()

    parsed = urlsplit(configuration.url)
    assert parsed.scheme == "postgresql+asyncpg"
    assert parsed.hostname == "localhost"
    assert parsed.path == f"/{REQUIRED_TEST_DB}"
    assert configuration.connect_args == {}


def test_development_database_requires_a_local_non_test_postgres_url(monkeypatch):
    monkeypatch.setenv(APP_ENVIRONMENT_ENV, "development")
    monkeypatch.setenv(
        "MYMONEY_DEV_DATABASE_URL",
        "postgresql://dev-user:test-only-password@127.0.0.1:5432/mymoney_dev",
    )

    configuration = Settings().get_database_configuration()

    parsed = urlsplit(configuration.url)
    assert parsed.scheme == "postgresql+asyncpg"
    assert parsed.hostname == "127.0.0.1"
    assert parsed.path == "/mymoney_dev"
    assert configuration.connect_args == {}


def test_development_database_rejects_remote_or_test_targets(monkeypatch):
    monkeypatch.setenv(APP_ENVIRONMENT_ENV, "development")
    for url in (
        "postgresql://dev-user:test-only-password@db.example.test/mymoney_dev",
        f"postgresql://dev-user:test-only-password@localhost/{REQUIRED_TEST_DB}",
    ):
        monkeypatch.setenv("MYMONEY_DEV_DATABASE_URL", url)
        with pytest.raises(ConfigurationError) as exc_info:
            Settings().get_database_configuration()
        assert url not in str(exc_info.value)
        assert "test-only-password" not in str(exc_info.value)


def test_production_database_uses_verified_tls_and_bounded_pool(monkeypatch):
    _set_production_environment(monkeypatch)

    configuration = Settings().get_database_configuration()

    parsed = urlsplit(configuration.url)
    tls_context = configuration.connect_args["ssl"]
    assert parsed.scheme == "postgresql+asyncpg"
    assert parsed.hostname == "db.example.test"
    assert parsed.path == "/mymoney_prod"
    assert "sslmode" not in parsed.query
    assert isinstance(tls_context, ssl.SSLContext)
    assert tls_context.verify_mode == ssl.CERT_REQUIRED
    assert tls_context.check_hostname
    assert configuration.pool_size > 0
    assert configuration.max_overflow >= 0
    assert configuration.pool_timeout > 0
    assert configuration.pool_recycle > 0
    assert "test-only-password" not in repr(configuration)


@pytest.mark.parametrize(
    "database_url",
    (
        "sqlite:///not-allowed",
        "postgresql://test-user:test-only-password@localhost/mymoney_prod",
        "postgresql://test-user:test-only-password@127.0.0.1/mymoney_prod",
        f"postgresql://test-user:test-only-password@db.example.test/{REQUIRED_TEST_DB}",
        "postgresql://test-user:test-only-password@db.example.test/mymoney_prod?sslmode=disable",
        "postgresql://test-user:test-only-password@db.example.test/mymoney_prod?sslmode=prefer",
        "postgresql://test-user:test-only-password@db.example.test/mymoney_prod?ssl=disable",
        "postgresql://test-user:test-only-password@db.example.test:invalid/mymoney_prod",
        "postgresql://test-user:test-only-password@db.localhost/mymoney_prod",
        "postgresql://test-user@db.example.test/mymoney_prod",
    ),
)
def test_production_rejects_invalid_or_insecure_database_urls(
    monkeypatch,
    database_url,
):
    _set_production_environment(monkeypatch, database_url=database_url)

    with pytest.raises(ConfigurationError) as exc_info:
        Settings().get_database_configuration()

    assert database_url not in str(exc_info.value)
    assert "test-only-password" not in str(exc_info.value)


def test_production_does_not_fall_back_to_test_database_environment(monkeypatch):
    _set_production_environment(monkeypatch)
    monkeypatch.setenv(
        "MYMONEY_TEST_DB_URL",
        "postgresql+asyncpg://test-user:test-only-password@localhost:5432/"
        + REQUIRED_TEST_DB,
    )

    configuration = Settings().get_database_configuration()

    assert urlsplit(configuration.url).hostname == "db.example.test"
    assert urlsplit(configuration.url).path == "/mymoney_prod"


def test_production_requires_its_database_url_even_if_test_url_exists(monkeypatch):
    _set_production_environment(monkeypatch)
    monkeypatch.delenv(PRODUCTION_DATABASE_URL_ENV)
    monkeypatch.setenv(
        "MYMONEY_TEST_DB_URL",
        "postgresql+asyncpg://test-user:test-only-password@localhost:5432/"
        + REQUIRED_TEST_DB,
    )

    with pytest.raises(ConfigurationError) as exc_info:
        Settings().get_database_configuration()

    assert PRODUCTION_DATABASE_URL_ENV in str(exc_info.value)
    assert "test-only-password" not in str(exc_info.value)


def test_production_requires_all_authentication_and_email_secrets(
    monkeypatch,
):
    secret_names = (
        "OTP_HMAC_SECRET",
        "AUTH_RATE_LIMIT_HMAC_SECRET",
        "AUTH_CSRF_HMAC_SECRET",
        "RESEND_API_KEY",
        "RESEND_FROM_EMAIL",
    )
    for secret_name in secret_names:
        _set_production_environment(monkeypatch)
        monkeypatch.delenv(secret_name)
        with pytest.raises(ConfigurationError) as exc_info:
            Settings().validate_production_configuration()
        assert secret_name in str(exc_info.value)
        assert "test-only-password" not in str(exc_info.value)


def test_production_requires_explicit_secure_cookies(monkeypatch):
    _set_production_environment(monkeypatch)
    monkeypatch.delenv("SESSION_COOKIE_SECURE")
    with pytest.raises(ConfigurationError) as exc_info:
        Settings().validate_production_configuration()
    assert "SESSION_COOKIE_SECURE" in str(exc_info.value)

    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    with pytest.raises(ConfigurationError):
        Settings().validate_production_configuration()


def test_production_authentication_secrets_must_be_distinct(monkeypatch):
    _set_production_environment(monkeypatch)
    monkeypatch.setenv("AUTH_CSRF_HMAC_SECRET", "test-only-otp-secret-" + "a" * 32)
    with pytest.raises(ConfigurationError) as exc_info:
        Settings().validate_production_configuration()
    assert "distinct" in str(exc_info.value)


def test_runtime_validation_requires_secrets_only_in_production(monkeypatch):
    monkeypatch.setenv(APP_ENVIRONMENT_ENV, "test")
    Settings().validate_runtime_configuration()

    _set_production_environment(monkeypatch)
    monkeypatch.delenv("OTP_HMAC_SECRET")
    with pytest.raises(ConfigurationError):
        Settings().validate_runtime_configuration()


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
    assert script.get_heads() == ["0006_demo_import_dedupe"]
    source = (ROOT / "backend" / "alembic" / "env.py").read_text(encoding="utf-8")
    assert "get_database_configuration" in source
    assert "get_verified_test_db_url" not in source
    assert "settings.validate_safety" not in source
    assert "connect_args=dict(database_configuration.connect_args)" in source
    assert "pool.NullPool" in source
    assert "escape_config_value" in source
    assert "sqlite" not in source.lower()
