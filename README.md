# MyMoney

MyMoney contains a legacy single-owner local preview and a modular multi-user
application. The modular FastAPI application in `backend/app/main.py` is the
production architecture; root `app.py` is not a production entry point.

## Run locally

Install the requirements, configure owner authentication as below, then run:

```powershell
python -m pip install -r requirements.txt
python -m pip install uvicorn
uvicorn app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/`.

## Configure owner authentication

The root app protects all `/api/` routes, including finance, journal, voice, and backup/restore APIs. It fails closed when the owner password hash or session secret is missing or invalid. Configure both values in the server environment; do not commit them or store them in a tracked file.

In PowerShell, generate a PBKDF2-SHA256 password hash. The password is prompted without echo:

```powershell
$env:MYMONEY_OWNER_PASSWORD_HASH = (python -c "import getpass,hashlib,secrets; p=getpass.getpass('Owner password: '); s=secrets.token_bytes(16); d=hashlib.pbkdf2_hmac('sha256',p.encode(),s,600000); print(f'pbkdf2_sha256$600000${s.hex()}${d.hex()}')")
$env:MYMONEY_SESSION_SECRET = (python -c "import secrets; print(secrets.token_urlsafe(48))")
```

Keep the session secret stable between restarts; rotating it invalidates existing sessions. Use a secret manager or protected environment configuration in deployment. The owner session expires after 12 hours, uses an HttpOnly SameSite=Strict cookie, and requires a same-origin CSRF token for state-changing requests. Non-local access requires HTTPS. Localhost is allowed over HTTP for development.

The SQLite database and backup files are private runtime data. Keep them out of source control.

## Modular backend environments

Install the modular backend dependencies from the repository root:

```powershell
python -m pip install -r backend/requirements.txt
```

Run its website and API locally with `uvicorn backend.app.main:app`. The
backend requires a configured PostgreSQL environment; it does not fall back to
the legacy SQLite database.

The multi-user application uses `backend/app/main.py`; the root `app.py` remains
the local single-owner SQLite application and is not the production entry point.
The modular backend requires an explicit `APP_ENV`:

- `development` requires `MYMONEY_DEV_DATABASE_URL` and accepts only a local
  PostgreSQL database other than `mymoney_test_pg`.
- `test` preserves the local PostgreSQL test target `mymoney_test_pg`.
- `production` requires `DATABASE_URL` for PostgreSQL, rejects local and test
  databases, and enforces certificate-verified TLS. It never falls back to
  SQLite or test settings.

Production application startup also requires `OTP_HMAC_SECRET`,
`AUTH_RATE_LIMIT_HMAC_SECRET`, `AUTH_CSRF_HMAC_SECRET`, `RESEND_API_KEY`,
`RESEND_FROM_EMAIL`, and an explicitly enabled `SESSION_COOKIE_SECURE`.
Authentication HMAC secrets must be distinct. Supply secret values through the
deployment platform's protected environment or secret manager; do not put them
in source control or chat.

Production database connections use a bounded SQLAlchemy pool with connection
health checks. Alembic accepts the explicitly configured production database
for a separately controlled migration job; migrations are not run when the
application starts. After provisioning the production environment variables
through the deployment secret manager, apply migrations as a separate,
reviewed release operation from the repository root:

```powershell
python -m alembic -c backend/alembic.ini upgrade head
```

Do not run this command against a production database until the migration has
been reviewed, a backup is available, and the target URL is independently
verified.

## Modular website and account pages

Run the multi-user website and APIs from the same FastAPI application:
`backend.app.main:app`. It serves the Jinja2 landing and account pages, along
with the existing assets under `static/`, on the same origin as the `/api/`
routes. The root `app.py` remains a separate local single-owner preview and is
not used by this application.

The website provides `/`, `/login`, `/register`, `/verify-email`,
`/forgot-password`, `/reset-password`, and `/workspace`. Account forms call
the existing `/api/auth` endpoints and keep CSRF values in page memory; session
tokens remain in server-issued HttpOnly cookies.

`/workspace` requires a valid registered-user or demo session and serves the
existing finance SPA against the modular, user-scoped APIs. Explore Demo
creates an isolated workspace with fictional records, a server-enforced
24-hour idle expiry, and a reset action. Demo cleanup runs hourly in
production.
Migration `0006_demo_import_dedupe` must be applied as a separate controlled
deployment operation before enabling these features.

The PDF Statement Import page extracts selectable PDF text in memory, provides
editable transaction previews, and imports only rows explicitly selected and
confirmed by the signed-in user. It does not use OCR or external AI; image-only
or ambiguous statement rows are not automatically imported.

Tell MyMoney's voice transaction parsing is not available in the modular
backend and is clearly disabled there. Transactional email uses Resend, but
real delivery requires an API key and a sender address on a verified Resend
domain. No production PostgreSQL integration, backup/restore, viewport matrix,
or real Resend delivery has been verified as part of this implementation.
