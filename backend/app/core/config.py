"""Application configuration and database-target checks for MyMoney.

Connection settings are read from the environment when a URL is requested.
Secrets are never included in error messages or in ``Settings``'s representation.
"""

import ipaddress
import os
import ssl
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

REQUIRED_TEST_DB = "mymoney_test_pg"
ALLOWED_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
ALLOWED_PORT = 5432
ALLOWED_SCHEME = "postgresql+asyncpg"
APP_ENVIRONMENT_ENV = "APP_ENV"
DEVELOPMENT_DATABASE_URL_ENV = "MYMONEY_DEV_DATABASE_URL"
PRODUCTION_DATABASE_URL_ENV = "DATABASE_URL"
PRODUCTION_SSL_MODES = frozenset({"require", "verify-ca", "verify-full"})
DATABASE_POOL_SIZE = 5
DATABASE_MAX_OVERFLOW = 5
DATABASE_POOL_TIMEOUT_SECONDS = 30
DATABASE_POOL_RECYCLE_SECONDS = 1800
MINIMUM_OTP_SECRET_LENGTH = 32
OTP_SECRET_ENV = "OTP_HMAC_SECRET"
MINIMUM_AUTH_RATE_LIMIT_SECRET_LENGTH = 32
AUTH_RATE_LIMIT_SECRET_ENV = "AUTH_RATE_LIMIT_HMAC_SECRET"
AUTH_CSRF_SECRET_ENV = "AUTH_CSRF_HMAC_SECRET"
MINIMUM_AUTH_CSRF_SECRET_LENGTH = 32


class ConfigurationError(RuntimeError):
    """Raised when required configuration is missing or unsafe."""


@dataclass(frozen=True)
class DatabaseConfiguration:
    """Resolved database settings without exposing connection secrets in reprs."""

    url: str = field(repr=False)
    connect_args: dict[str, object] = field(default_factory=dict, repr=False)
    pool_size: int = DATABASE_POOL_SIZE
    max_overflow: int = DATABASE_MAX_OVERFLOW
    pool_timeout: int = DATABASE_POOL_TIMEOUT_SECONDS
    pool_recycle: int = DATABASE_POOL_RECYCLE_SECONDS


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
        return "Settings()"

    def get_application_environment(self) -> str:
        """Return the explicitly selected environment; never infer production mode."""
        value = os.environ.get(APP_ENVIRONMENT_ENV)
        if value is None or not value.strip():
            raise ConfigurationError(
                f"{APP_ENVIRONMENT_ENV} must be set to development, test, or production."
            )
        environment = value.strip().casefold()
        if environment not in {"development", "test", "production"}:
            raise ConfigurationError(
                f"{APP_ENVIRONMENT_ENV} must be development, test, or production."
            )
        return environment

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

    @staticmethod
    def _required_environment_value(name: str) -> str:
        value = os.environ.get(name)
        if value is None or not value.strip() or value != value.strip():
            raise ConfigurationError(f"{name} must be set to a non-empty value.")
        return value

    @staticmethod
    def _is_loopback_host(host: str) -> bool:
        normalized_host = host.casefold().rstrip(".")
        if normalized_host in {
            "localhost",
            "localhost.localdomain",
            "localhost6",
            "localhost6.localdomain6",
        } or normalized_host.endswith(".localhost"):
            return True
        try:
            address = ipaddress.ip_address(normalized_host)
        except ValueError:
            return False
        return address.is_loopback or address.is_unspecified

    @classmethod
    def _normalize_postgres_url(
        cls,
        value: str,
        *,
        environment_variable: str,
        allow_local_host: bool,
    ) -> tuple[str, bool]:
        """Validate and normalize a PostgreSQL URL without echoing its contents."""
        try:
            parsed = urlsplit(value)
            host = parsed.hostname
            username = parsed.username
            password = parsed.password
            port = parsed.port
            query_items = parse_qsl(parsed.query, keep_blank_values=True)
        except ValueError:
            raise ConfigurationError(
                f"{environment_variable} must be a valid PostgreSQL connection URL."
            ) from None

        if parsed.scheme.casefold() not in {
            "postgres",
            "postgresql",
            "postgresql+asyncpg",
        }:
            raise ConfigurationError(
                f"{environment_variable} must use a PostgreSQL driver."
            )
        if (
            not host
            or host != host.strip()
            or any(character.isspace() for character in host)
            or not username
            or not password
            or not parsed.path.strip("/")
            or port == 0
        ):
            raise ConfigurationError(
                f"{environment_variable} must include a database, host, username, and password."
            )
        if parsed.fragment:
            raise ConfigurationError(
                f"{environment_variable} must not include a URL fragment."
            )

        if allow_local_host:
            if not cls._is_loopback_host(host):
                raise ConfigurationError(
                    f"{environment_variable} must target a local development PostgreSQL server."
                )
        elif cls._is_loopback_host(host):
            raise ConfigurationError(
                f"{environment_variable} must not target a local database."
            )

        database_name = unquote(parsed.path.lstrip("/"))
        if "/" in database_name or any(
            character.isspace() for character in database_name
        ):
            raise ConfigurationError(
                f"{environment_variable} must name one PostgreSQL database."
            )
        if database_name.casefold() == REQUIRED_TEST_DB.casefold():
            raise ConfigurationError(
                f"{environment_variable} must not target the test database."
            )

        tls_required = False
        normalized_query: list[tuple[str, str]] = []
        seen_tls_parameters: set[str] = set()
        for key, query_value in query_items:
            normalized_key = key.casefold()
            normalized_value = query_value.casefold()
            if normalized_key == "sslmode":
                if (
                    normalized_key in seen_tls_parameters
                    or normalized_value not in PRODUCTION_SSL_MODES
                ):
                    raise ConfigurationError(
                        f"{environment_variable} contains an insecure or invalid TLS mode."
                    )
                seen_tls_parameters.add(normalized_key)
                tls_required = True
            elif normalized_key == "ssl":
                if normalized_key in seen_tls_parameters or normalized_value not in (
                    PRODUCTION_SSL_MODES | {"true", "1"}
                ):
                    raise ConfigurationError(
                        f"{environment_variable} contains an insecure or invalid TLS setting."
                    )
                seen_tls_parameters.add(normalized_key)
                tls_required = True
            elif normalized_key == "sslrootcert":
                raise ConfigurationError(
                    f"{environment_variable} must use the system trust store for TLS."
                )
            else:
                normalized_query.append((key, query_value))

        scheme = "postgresql+asyncpg"
        normalized_url = urlunsplit(
            (
                scheme,
                parsed.netloc,
                parsed.path,
                urlencode(normalized_query),
                "",
            )
        )
        return normalized_url, tls_required

    def get_verified_development_db_url(self) -> str:
        """Return an explicitly configured local development PostgreSQL URL."""
        if self.get_application_environment() != "development":
            raise ConfigurationError(
                f"{DEVELOPMENT_DATABASE_URL_ENV} is available only in development."
            )
        value = self._required_environment_value(DEVELOPMENT_DATABASE_URL_ENV)
        normalized_url, _ = self._normalize_postgres_url(
            value,
            environment_variable=DEVELOPMENT_DATABASE_URL_ENV,
            allow_local_host=True,
        )
        return normalized_url

    def get_production_database_url(self) -> str:
        """Return a production PostgreSQL URL, rejecting local and test targets."""
        if self.get_application_environment() != "production":
            raise ConfigurationError(
                f"{PRODUCTION_DATABASE_URL_ENV} is available only in production."
            )
        value = self._required_environment_value(PRODUCTION_DATABASE_URL_ENV)
        normalized_url, _ = self._normalize_postgres_url(
            value,
            environment_variable=PRODUCTION_DATABASE_URL_ENV,
            allow_local_host=False,
        )
        return normalized_url

    def get_database_configuration(self) -> DatabaseConfiguration:
        """Resolve the database configuration for the explicit application mode."""
        environment = self.get_application_environment()
        if environment == "test":
            return DatabaseConfiguration(url=self.get_verified_test_db_url())
        if environment == "development":
            raw_url = self._required_environment_value(DEVELOPMENT_DATABASE_URL_ENV)
            url, tls_required = self._normalize_postgres_url(
                raw_url,
                environment_variable=DEVELOPMENT_DATABASE_URL_ENV,
                allow_local_host=True,
            )
            return DatabaseConfiguration(
                url=url,
                connect_args=(
                    {"ssl": ssl.create_default_context()} if tls_required else {}
                ),
            )

        raw_url = self._required_environment_value(PRODUCTION_DATABASE_URL_ENV)
        url, _ = self._normalize_postgres_url(
            raw_url,
            environment_variable=PRODUCTION_DATABASE_URL_ENV,
            allow_local_host=False,
        )
        return DatabaseConfiguration(
            url=url,
            connect_args={"ssl": ssl.create_default_context()},
        )

    def validate_production_configuration(self) -> None:
        """Fail closed unless production database, auth, cookie, and email settings exist."""
        if self.get_application_environment() != "production":
            raise ConfigurationError(
                "Production configuration validation requires APP_ENV=production."
            )

        self.get_production_database_url()
        secrets = (
            self.get_otp_hmac_secret(),
            self.get_auth_rate_limit_hmac_secret(),
            self.get_auth_csrf_hmac_secret(),
        )
        if len(set(secrets)) != len(secrets):
            raise ConfigurationError(
                "Production authentication secrets must be distinct."
            )

        secure_setting = os.environ.get("SESSION_COOKIE_SECURE")
        if secure_setting is None or not self.get_session_cookie_secure():
            raise ConfigurationError(
                "SESSION_COOKIE_SECURE must be explicitly enabled in production."
            )
        self._required_environment_value("RESEND_API_KEY")
        self._required_environment_value("RESEND_FROM_EMAIL")

    def validate_runtime_configuration(self) -> None:
        """Validate all production-only secrets before the API starts."""
        if self.get_application_environment() == "production":
            self.validate_production_configuration()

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
