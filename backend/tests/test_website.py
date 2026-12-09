"""Website route tests using the test app without opening a database connection."""

import uuid

import httpx
import pytest
import pytest_asyncio

from backend.app.api.auth import get_current_user
from backend.app.main import app
from backend.app.schemas.auth import UserSafeDetails


@pytest_asyncio.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as test_client:
        yield test_client


@pytest.mark.parametrize(
    ("path", "action"),
    [
        ("/login", 'data-auth-action="login"'),
        ("/register", 'data-auth-action="register"'),
        ("/verify-email", 'data-auth-action="verify-email"'),
        ("/verify-email", 'data-auth-action="resend-verification"'),
        ("/forgot-password", 'data-auth-action="forgot-password"'),
        ("/reset-password", 'data-auth-action="reset-password"'),
    ],
)
@pytest.mark.asyncio
async def test_account_pages_render_their_auth_forms(client, path, action):
    response = await client.get(path)

    assert response.status_code == 200
    assert action in response.text
    assert "/static/css/site.css" in response.text
    assert "/static/js/site.js" in response.text
    assert "/static/js/app.js" not in response.text


@pytest.mark.asyncio
async def test_landing_page_offers_account_actions_and_isolated_demo(client):
    response = await client.get("/")

    assert response.status_code == 200
    assert "Log In" in response.text
    assert "Create Account" in response.text
    assert "Explore Demo" in response.text
    assert 'data-auth-action="demo"' in response.text
    assert "expires after 24 hours of inactivity" in response.text


@pytest.mark.asyncio
async def test_site_static_assets_are_served_by_the_modular_app(client):
    css_response = await client.get("/static/css/site.css")
    js_response = await client.get("/static/js/site.js")
    favicon_response = await client.get("/static/favicon.svg")

    assert css_response.status_code == 200
    assert "text/css" in css_response.headers["content-type"]
    assert "@media (max-width: 640px)" in css_response.text
    assert js_response.status_code == 200
    assert "javascript" in js_response.headers["content-type"]
    assert '"/api/auth/csrf"' in js_response.text
    assert "localStorage" not in js_response.text
    assert "sessionStorage" not in js_response.text
    assert favicon_response.status_code == 200
    assert "image/svg+xml" in favicon_response.headers["content-type"]
    app_js = await client.get("/static/js/app.js")
    statement_js = await client.get("/static/js/statement-import.js")
    assert app_js.status_code == 200
    assert "statement-import.js" in app_js.text
    assert statement_js.status_code == 200
    assert "registerStatementImporter" in statement_js.text


@pytest.mark.asyncio
async def test_login_rejects_a_missing_csrf_token(client, monkeypatch):
    monkeypatch.setenv(
        "AUTH_CSRF_HMAC_SECRET",
        "website-test-csrf-secret-with-more-than-32-bytes",
    )

    response = await client.post(
        "/api/auth/login",
        json={
            "username_or_email": "user@example.test",
            "password": "TestPassword123!",
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "CSRF validation failed."


@pytest.mark.asyncio
async def test_workspace_requires_a_registered_user_session(client):
    response = await client.get("/workspace")

    assert response.status_code == 401
    assert response.json()["detail"] == "Authentication required."


@pytest.mark.asyncio
async def test_workspace_uses_the_authenticated_user_not_a_query_user_id(
    client,
    monkeypatch,
):
    user = UserSafeDetails(
        user_id=uuid.uuid4(),
        username="signed_in_user",
        email="private@example.test",
        is_verified=True,
    )
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)

    response = await client.get(f"/workspace?user_id={uuid.uuid4()}")

    assert response.status_code == 200
    assert 'class="workspace-app"' in response.text
    assert 'id="view"' in response.text
    assert "/static/js/app.js" in response.text
    assert "private@example.test" not in response.text
    assert str(user.user_id) not in response.text
    assert response.headers["cache-control"] == "no-store"
