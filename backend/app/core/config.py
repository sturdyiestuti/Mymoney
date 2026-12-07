"""Application configuration and database-target checks for MyMoney.

Connection settings are read from the environment when a URL is requested.
Secrets are never included in error messages or in ``Settings``'s representation.
"""

import os
from pathlib import Path
from urllib.parse import quote, urlsplit

REQUIRED_TEST_DB = "mymoney_test_pg"
ALLOWED_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
ALLOWED_PORT = 5432
ALLOWED_SCHEME = "postgresql+asyncpg"
MINIMUM_OTP_SECRET_LENGTH = 32
OTP_SECRET_ENV = "OTP_HMAC_SECRET"
MINIMUM_AUTH_RATE_LIMIT_SECRET_LENGTH = 32
AUTH_RATE_LIMIT_SECRET_ENV = "AUTH_RATE_LIMIT_HMAC_SECRET"
AUTH_CSRF_SECRET_ENV = "AUTH_CSRF_HMAC_SECRET"
MINIMUM_AUTH_CSRF_SECRET_LENGTH = 32


class ConfigurationError(RuntimeError):
    """Raised when required configuration is missing or unsafe."""


def escape_config_value(value: str) -> str:
    """Escape percent signs so ConfigParser does not interpolate a URL."""
    return value.replace("%", "%%")


def _default_pgpass_path() -> Path | None:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    return Path(appdata) / "postgresql" / "pgpass.conf"


def _split_pgpass_line(line: str) -> list[str] | None:
    """Split a pgpass line on unescaped colons. The password may contain colons."""
    fields: list[str] = []
    current: list[str] = []
    escaped = False
    for char in line:
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            fields.append("".join(current))
            current = []
        else:
            current.append(char)
    fields.append("".join(current))
    if len(fields) < 5:
        return None
    if len(fields) > 5:
        password = ":".join(fields[4:])
        fields = fields[:4] + [password]
    return fields


def _local_host(value: str) -> bool:
    return value.lower() in ALLOWED_HOSTS


def get_pgpass_password(
    user: str = "postgres",
    host: str = "localhost",
    port: int = ALLOWED_PORT,
    database: str = REQUIRED_TEST_DB,
    pgpass_path: Path | None = None,
) -> str | None:
    """Return a pgpass password for the local test database, or None.

    Entries for other databases or non-local hosts are ignored. The returned
    value is a credential and must not be logged, printed, or placed in errors.
    """
    if not _local_host(host) or port != ALLOWED_PORT or database != REQUIRED_TEST_DB:
        return None

    path = pgpass_path if pgpass_path is not None else _default_pgpass_path()
    if path is None or not path.is_file():
        return None

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None

    requested_host = host.lower()
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        fields = _split_pgpass_line(line)
        if fields is None:
            continue
        entry_host, entry_port, entry_db, entry_user, entry_password = fields
        entry_host = entry_host.lower()
        host_ok = entry_host == "*" or entry_host == requested_host or (
            _local_host(entry_host) and _local_host(requested_host)
        )
        port_ok = entry_port == "*" or entry_port == str(port)
        db_ok = entry_db == "*" or entry_db == database
        user_ok = entry_user == "*" or entry_user == user
        if host_ok and port_ok and db_ok and user_ok:
            return entry_password
    return None


class Settings:
    """Lazy environment-backed settings. No secrets are stored on the instance."""

    def __repr__(self) -> str:
        return f"Settings(database={REQUIRED_TEST_DB!r})"

    def get_otp_hmac_secret(self) -> str:
        """Return OTP_HMAC_SECRET, or raise if it is missing or too short."""
        secret = os.environ.get(OTP_SECRET_ENV)
        if secret is None or len(secret.strip()) < MINIMUM_OTP_SECRET_LENGTH:
            raise ConfigurationError(
                f"{OTP_SECRET_ENV} must be set to a value with at least "
                f"{MINIMUM_OTP_SECRET_LENGTH} non-whitespace characters."
            )
        return secret

    def get_auth_rate_limit_hmac_secret(self) -> str:
        """Return the dedicated rate-limit HMAC secret, or fail closed."""
        secret = os.environ.get(AUTH_RATE_LIMIT_SECRET_ENV)
        if (
            secret is None
            or secret != secret.strip()
            or len(secret) < MINIMUM_AUTH_RATE_LIMIT_SECRET_LENGTH
        ):
            raise ConfigurationError(
                f"{AUTH_RATE_LIMIT_SECRET_ENV} must be set to a value with at "
                f"least {MINIMUM_AUTH_RATE_LIMIT_SECRET_LENGTH} characters."
            )
        return secret

    def get_auth_csrf_hmac_secret(self) -> str:
        """Return the dedicated CSRF HMAC secret, or fail closed."""
        secret = os.environ.get(AUTH_CSRF_SECRET_ENV)
        if (
            secret is None
            or secret != secret.strip()
            or len(secret) < MINIMUM_AUTH_CSRF_SECRET_LENGTH
        ):
            raise ConfigurationError(
                f"{AUTH_CSRF_SECRET_ENV} must be set to a value with at "
                f"least {MINIMUM_AUTH_CSRF_SECRET_LENGTH} characters."
            )
        return secret

    def get_session_cookie_secure(self) -> bool:
        """Default cookies to Secure and allow HTTP only in explicit local modes."""
        raw_value = os.environ.get("SESSION_COOKIE_SECURE")
        if raw_value is None:
            return True

        value = raw_value.strip().casefold()
        if value in {"true", "1", "yes", "on"}:
            return True
        if value not in {"false", "0", "no", "off"}:
            raise ConfigurationError(
                "SESSION_COOKIE_SECURE must be a boolean setting."
            )

        environment = os.environ.get("APP_ENV", "production").strip().casefold()
        if environment not in {"development", "dev", "local", "test"}:
            raise ConfigurationError(
                "Insecure session cookies are allowed only in local development or tests."
            )
        return False

    @property
    def OTP_HMAC_SECRET(self) -> str:
        return self.get_otp_hmac_secret()

    def get_verified_test_db_url(self, async_driver: bool = True) -> str:
        """Build or accept a URL only for local PostgreSQL database mymoney_test_pg."""
        if not async_driver:
            raise ConfigurationError(
                "Only the postgresql+asyncpg driver is allowed."
            )

        override = os.environ.get("MYMONEY_TEST_DB_URL")
        if override:
            self.validate_safety(override)
            return override

        host = os.environ.get("POSTGRES_HOST", "localhost")
        port_text = os.environ.get("POSTGRES_PORT", str(ALLOWED_PORT))
        try:
            port = int(port_text)
        except (TypeError, ValueError):
            raise ConfigurationError(
                "Database port is not allowed. Connections are limited to port 5432."
            ) from None
        if not _local_host(host) or port != ALLOWED_PORT:
            raise ConfigurationError(
                "Database target is not allowed. Connections are limited to "
                "localhost on port 5432 and database 'mymoney_test_pg'."
            )

        user = os.environ.get("POSTGRES_USER", "postgres")
        password = os.environ.get("MYMONEY_TEST_PG_PASSWORD")
        if password is None:
            password = os.environ.get("POSTGRES_PASSWORD")
        if password is None:
            password = get_pgpass_password(user=user, host=host, port=port) or ""

        host_for_url = f"[{host}]" if ":" in host else host
        url = (
            f"{ALLOWED_SCHEME}://{quote(user, safe='')}:{quote(password, safe='')}"
            f"@{host_for_url}:{port}/{REQUIRED_TEST_DB}"
        )
        self.validate_safety(url)
        return url

    @staticmethod
    def validate_safety(url: str) -> None:
        """Reject every database target other than local asyncpg mymoney_test_pg.

        Error text names the failed rule only. It does not include the URL,
        username, or password.
        """
        if not isinstance(url, str) or not url.strip():
            raise ConfigurationError(
                "A PostgreSQL connection URL is required. "
                "SQLite and empty defaults are not allowed."
            )

        parsed = urlsplit(url.strip())
        scheme = (parsed.scheme or "").lower()
        if "sqlite" in scheme or scheme != ALLOWED_SCHEME:
            raise ConfigurationError(
                "Only the postgresql+asyncpg driver is allowed. "
                "SQLite and other drivers are rejected."
            )

        host = (parsed.hostname or "").lower()
        if host not in ALLOWED_HOSTS:
            raise ConfigurationError(
                "Database host is not allowed. Connections are limited to localhost."
            )

        if parsed.port != ALLOWED_PORT:
            raise ConfigurationError(
                "Database port is not allowed. Connections are limited to port 5432."
            )

        database = parsed.path[1:] if parsed.path.startswith("/") else parsed.path
        if database != REQUIRED_TEST_DB:
            raise ConfigurationError(
                "Target database must be 'mymoney_test_pg'."
            )

        if parsed.query or parsed.fragment:
            raise ConfigurationError(
                "Database URL must not include query parameters or fragments."
            )


settings = Settings()
