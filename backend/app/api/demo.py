"""Rate-limited demo workspace creation and reset."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.auth import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    get_current_user,
    get_rate_limiter,
    require_csrf,
)
from backend.app.core.config import settings
from backend.app.core.database import get_db
from backend.app.core.security import generate_csrf_token
from backend.app.schemas.auth import UserSafeDetails
from backend.app.services.demo import (
    DEMO_COOKIE_NAME,
    DEMO_IDLE_TTL,
    create_demo_workspace,
    end_demo_session,
    reset_demo_workspace,
)
from backend.app.services.rate_limit import (
    DEMO_CREATION_POLICY,
    DEMO_CREATION_SCOPE,
    PersistentRateLimiter,
    RateLimitExceeded,
    RateLimitSubjectError,
    direct_client_ip,
)

router = APIRouter(tags=["isolated demo"])


class DemoCreateResponse(BaseModel):
    csrf_token: str
    expires_at: datetime


class DemoResetResponse(BaseModel):
    reset: bool


def _set_demo_cookie(response: Response, token: str, expires_at: datetime) -> None:
    secure = settings.get_session_cookie_secure()
    max_age = max(0, int((expires_at - datetime.now(expires_at.tzinfo)).total_seconds()))
    response.set_cookie(
        key=DEMO_COOKIE_NAME,
        value=token,
        max_age=max_age,
        expires=expires_at,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )


@router.post("/api/demo", response_model=DemoCreateResponse, status_code=201)
async def start_demo(
    request: Request,
    response: Response,
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
    limiter: PersistentRateLimiter = Depends(get_rate_limiter),
) -> DemoCreateResponse:
    if request.cookies.get(SESSION_COOKIE_NAME):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Sign out of the registered account before starting a demo.",
        )
    try:
        await limiter.check_and_record(
            DEMO_CREATION_SCOPE,
            direct_client_ip(request),
            DEMO_CREATION_POLICY,
        )
    except RateLimitExceeded as error:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many demo workspaces requested. Please try again later.",
            headers={"Retry-After": str(error.retry_after_seconds)},
        ) from error
    except RateLimitSubjectError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The request could not be processed.",
        ) from error

    previous_token = request.cookies.get(DEMO_COOKIE_NAME)
    if previous_token:
        await end_demo_session(previous_token, session)
    created = await create_demo_workspace(session)
    csrf_token = generate_csrf_token(created.session_token)
    _set_demo_cookie(response, created.session_token, created.expires_at)
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        max_age=int(DEMO_IDLE_TTL.total_seconds()),
        path="/",
        secure=settings.get_session_cookie_secure(),
        httponly=False,
        samesite="lax",
    )
    response.headers["Cache-Control"] = "no-store"
    return DemoCreateResponse(csrf_token=csrf_token, expires_at=created.expires_at)


@router.post("/api/demo/reset", response_model=DemoResetResponse)
async def reset_demo(
    request: Request,
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> DemoResetResponse:
    token = request.cookies.get(DEMO_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=404, detail="Demo workspace not found.")
    await reset_demo_workspace(current_user.user_id, token, session)
    response.headers["Cache-Control"] = "no-store"
    response.status_code = status.HTTP_200_OK
    return DemoResetResponse(reset=True)
