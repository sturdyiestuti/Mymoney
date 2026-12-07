# Authentication session integration

The authentication API is mounted at `/api/auth`. Browser requests must use
`credentials: "include"` so the browser sends the HttpOnly session cookie.

1. Request `GET /api/auth/csrf` before login. Keep the returned `csrf_token` in
   frontend memory; the server also sets a host-only CSRF cookie.
2. Send `POST /api/auth/login` with JSON fields `username_or_email` and
   `password`, plus `X-CSRF-Token: <csrf_token>`. The response sets the
   HttpOnly session cookie and returns a new CSRF token bound to that session.
3. Use `GET /api/auth/me` to retrieve safe account details. Do not read, copy,
   or persist the session cookie in frontend code.
4. Include the current `X-CSRF-Token` header on `POST /api/auth/logout` and on
   future state-changing requests made with the session cookie. Refresh the
   token from `GET /api/auth/csrf` when needed.

Session cookies are `HttpOnly`, `SameSite=Lax`, and `Path=/`, with no broad
`Domain` attribute. `Secure` is enabled by default and cannot be disabled in
production. For local HTTP development only, explicitly set
`APP_ENV=development` and `SESSION_COOKIE_SECURE=false`.

The server requires `AUTH_CSRF_HMAC_SECRET` to sign session-bound CSRF tokens.
Keep this secret outside source control. The frontend must never treat the CSRF
token as an authentication credential.

## Modular finance APIs

The modular backend also exposes authenticated budgets, savings, and loans at
`/api/budgets`, `/api/savings`, and `/api/loans`. Browser writes must include
the current `X-CSRF-Token` header and session cookies. The server derives the
account owner from the validated session; clients must not send `user_id` as
authority. Budget lists put active periods first and sort them by earliest end
date, matching the existing active-budget picker. These APIs are not yet wired
into the legacy frontend.

The modular backend also exposes private journal and mood history at
`/api/journal` and `/api/journal/mood-history`, plus user-scoped financial
reports at `/api/reports` and `/api/reports/custom`. Predictions are available
at `/api/predictions/{budget_id}`. These endpoints require the same session
cookie; journal writes also require `X-CSRF-Token`. Journal text is analyzed
locally for explicitly mentioned themes and is never sent to an external AI
service. Journal responses use `Cache-Control: no-store`. These APIs are not
yet wired into the legacy frontend.

## Personal backup and restore

- `GET /api/backup/export` downloads the authenticated account's version 1
  JSON backup. It contains financial and journal records, but no account
  credentials, session data, rate-limit data, or `user_id` fields.
- Send a backup as an `application/json` request body to
  `POST /api/backup/preview` to validate it and review record counts.
- To restore, send the same backup body to `POST /api/backup/restore` with the
  session cookies, `X-CSRF-Token`, and
  `X-Backup-Confirmation: RESTORE MY DATA`.

Restore is additive only: exact existing records are skipped; conflicting
record IDs or uniqueness conflicts reject the whole transaction. Existing
records are never updated or deleted. Exported files are integrity-signed and
bound to the exporting account, so another account cannot restore them. Keep
`AUTH_CSRF_HMAC_SECRET` stable to validate backups signed by this deployment.
Uploads are limited to 5 MiB. The APIs return no-store responses and do not log
backup contents. These personal exports do not replace encrypted automatic
server backups, point-in-time recovery, encryption-key management, or
production backup retention.

## Password recovery API

1. Submit `POST /api/auth/forgot-password` with `{"email": "<account email>"}`.
   The endpoint always returns the same generic response whether or not an
   eligible account exists; that response does not confirm email delivery.
   Email delivery runs after the response is sent so provider latency does not
   distinguish known from unknown accounts.
2. The password-reset email contains a short-lived `reset_code`. Submit it with
   the email and `new_password` to `POST /api/auth/reset-password`.
3. Reset codes expire after 15 minutes, allow at most three failed attempts,
   and can be used once. A successful reset revokes the account's existing
   sessions, so the user must sign in again.

Both endpoints apply persistent rate limits. Keep the reset code only as long
as needed to complete the reset and never log it or treat it as a session token.
