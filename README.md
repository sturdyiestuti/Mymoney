# MyMoney

MyMoney is a single-owner personal finance application. The root `app.py` serves the Jinja2 frontend and SQLite-backed finance API. The separate `backend/app` package is a different application.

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
