"""Jinja2 website routes served by the modular FastAPI application."""

from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from backend.app.api.auth import get_current_user
from backend.app.schemas.auth import UserSafeDetails

PROJECT_ROOT = Path(__file__).resolve().parents[2]
templates = Jinja2Templates(directory=str(PROJECT_ROOT / "templates"))
router = APIRouter(tags=["website"])


@router.get("/", response_class=HTMLResponse, name="landing_page")
async def landing_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="pages/landing.html",
        context={},
    )


@router.get("/login", response_class=HTMLResponse, name="login_page")
async def login_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="pages/auth/login.html",
        context={},
    )


@router.get("/register", response_class=HTMLResponse, name="register_page")
async def register_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="pages/auth/register.html",
        context={},
    )


@router.get("/verify-email", response_class=HTMLResponse, name="verify_email_page")
async def verify_email_page(
    request: Request,
    email: str = "",
) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="pages/auth/verify_email.html",
        context={"email": email},
    )


@router.get(
    "/forgot-password",
    response_class=HTMLResponse,
    name="forgot_password_page",
)
async def forgot_password_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="pages/auth/forgot_password.html",
        context={},
    )


@router.get(
    "/reset-password",
    response_class=HTMLResponse,
    name="reset_password_page",
)
async def reset_password_page(
    request: Request,
    email: str = "",
) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="pages/auth/reset_password.html",
        context={"email": email},
    )


@router.get("/workspace", response_class=HTMLResponse, name="workspace_page")
async def workspace_page(
    request: Request,
    current_user: UserSafeDetails = Depends(get_current_user),
) -> HTMLResponse:
    response = templates.TemplateResponse(
        request=request,
        name="pages/workspace.html",
        context={"user": current_user},
    )
    response.headers["Cache-Control"] = "no-store"
    return response
