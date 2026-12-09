"""Registration and email-verification HTTP endpoints."""

from datetime import datetime, timezone

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import ConfigurationError, settings
from backend.app.core.database import get_db
from backend.app.core.security import generate_csrf_token, verify_csrf_token
from backend.app.schemas.auth import (
    CsrfTokenResponse,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LoginRequest,
    LoginResponse,
    RegisterRequest,
    RegisterResponse,
    ResetPasswordRequest,
    ResetPasswordResponse,
    ResendVerificationRequest,
    ResendVerificationResponse,
    VerifyEmailRequest,
    VerifyEmailResponse,
    UserSafeDetails,
)
from backend.app.services.email import (
    BaseEmailService,
    EmailConfigurationError,
    get_email_service,
)
from backend.app.services.rate_limit import (
    PersistentRateLimiter,
    RateLimitExceeded,
    RateLimitSubjectError,
    rate_limiter,
)
from backend.app.services.registration import (
    DuplicateAccountError,
    InvalidVerificationCodeError,
    RegistrationEmailDeliveryError,
    register_account,
    resend_verification_email,
    verify_account_email,
)
from backend.app.services.password_reset import (
    InvalidPasswordResetError,
    deliver_password_reset_email,
    request_password_reset,
    reset_password as reset_account_password,
)
from backend.app.services.sessions import (
    CSRF_COOKIE_NAME,
    CSRF_PREAUTH_TTL,
    SESSION_COOKIE_NAME,
    IssuedSession,
    LoginRejectedError,
    SessionAuthenticationError,
    login_user,
    revoke_current_session,
    validate_session,
)
from backend.app.services.demo import (
    DEMO_COOKIE_NAME,
    DemoSessionAuthenticationError,
    end_demo_session,
    validate_demo_session,
)

router = APIRouter(prefix="/api/auth", tags=["authentication"])


def get_rate_limiter() -> PersistentRateLimiter:
    return rate_limiter


def _rate_limit_http_exception(error: RateLimitExceeded) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many requests. Please try again later.",
        headers={"Retry-After": str(error.retry_after_seconds)},
    )


def _configuration_http_exception() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Authentication services are not configured.",
    )


def _require_csrf(request: Request) -> None:
    session_token = request.cookies.get(SESSION_COOKIE_NAME) or request.cookies.get(
        DEMO_COOKIE_NAME
    )
    if not verify_csrf_token(
        request.headers.get("X-CSRF-Token"),
        request.cookies.get(CSRF_COOKIE_NAME),
        session_token,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF validation failed.",
        )


def require_csrf(request: Request) -> None:
    """Reusable dependency for state-changing cookie-authenticated routes."""
    try:
        _require_csrf(request)
    except ConfigurationError as error:
        raise _configuration_http_exception() from error


def _set_session_cookies(
    response: Response,
    issued_session: IssuedSession,
    secure: bool,
) -> None:
    now = datetime.now(timezone.utc)
    max_age = max(0, int((issued_session.idle_expires_at - now).total_seconds()))
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=issued_session.session_token,
        max_age=max_age,
        expires=issued_session.idle_expires_at,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=issued_session.csrf_token,
        max_age=max_age,
        expires=issued_session.idle_expires_at,
        path="/",
        secure=secure,
        httponly=False,
        samesite="lax",
    )


def _clear_session_cookies(response: Response, secure: bool) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )
    response.delete_cookie(
        key=CSRF_COOKIE_NAME,
        path="/",
        secure=secure,
        httponly=False,
        samesite="lax",
    )


@router.get("/csrf", response_model=CsrfTokenResponse)
async def csrf_token(request: Request, response: Response) -> CsrfTokenResponse:
    """Issue a signed CSRF token for the current browser context."""
    try:
        secure = settings.get_session_cookie_secure()
        session_token = request.cookies.get(SESSION_COOKIE_NAME) or request.cookies.get(
            DEMO_COOKIE_NAME
        )
        csrf_value = generate_csrf_token(session_token)
    except ConfigurationError as error:
        raise _configuration_http_exception() from error

    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_value,
        max_age=int(CSRF_PREAUTH_TTL.total_seconds()),
        path="/",
        secure=secure,
        httponly=False,
        samesite="lax",
    )
    response.headers["Cache-Control"] = "no-store"
    return CsrfTokenResponse(csrf_token=csrf_value)


@router.post("/login", response_model=LoginResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db),
    limiter: PersistentRateLimiter = Depends(get_rate_limiter),
) -> LoginResponse:
    try:
        secure = settings.get_session_cookie_secure()
        _require_csrf(request)
        issued = await login_user(payload, request, session, limiter)
    except RateLimitExceeded as error:
        raise _rate_limit_http_exception(error) from error
    except RateLimitSubjectError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The request could not be processed.",
        ) from error
    except ConfigurationError as error:
        raise _configuration_http_exception() from error
    except LoginRejectedError as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username/email or password.",
        ) from error

    _set_session_cookies(response, issued, secure)
    demo_token = request.cookies.get(DEMO_COOKIE_NAME)
    if demo_token:
        await end_demo_session(demo_token, session)
        response.delete_cookie(
            key=DEMO_COOKIE_NAME,
            path="/",
            secure=secure,
            httponly=True,
            samesite="lax",
        )
    response.headers["Cache-Control"] = "no-store"
    return LoginResponse(
        user=issued.user,
        csrf_token=issued.csrf_token,
    )


async def get_current_user(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> UserSafeDetails:
    session_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not session_token:
        demo_token = request.cookies.get(DEMO_COOKIE_NAME)
        if not demo_token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            )
        try:
            secure = settings.get_session_cookie_secure()
            validated_demo = await validate_demo_session(demo_token, session)
        except ConfigurationError as error:
            raise _configuration_http_exception() from error
        except DemoSessionAuthenticationError as error:
            response.delete_cookie(
                key=DEMO_COOKIE_NAME,
                path="/",
                secure=settings.get_session_cookie_secure(),
                httponly=True,
                samesite="lax",
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            ) from error

        max_age = max(
            0,
            int(
                (
                    validated_demo.expires_at
                    - datetime.now(timezone.utc)
                ).total_seconds()
            ),
        )
        response.set_cookie(
            key=DEMO_COOKIE_NAME,
            value=validated_demo.session_token,
            max_age=max_age,
            expires=validated_demo.expires_at,
            path="/",
            secure=secure,
            httponly=True,
            samesite="lax",
        )
        response.headers["Cache-Control"] = "no-store"
        return validated_demo.user

    try:
        secure = settings.get_session_cookie_secure()
        validated = await validate_session(session_token, session)
    except ConfigurationError as error:
        raise _configuration_http_exception() from error
    except SessionAuthenticationError as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        ) from error

    now = datetime.now(timezone.utc)
    max_age = max(0, int((validated.idle_expires_at - now).total_seconds()))
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=validated.session_token,
        max_age=max_age,
        expires=validated.idle_expires_at,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )
    response.headers["Cache-Control"] = "no-store"
    return validated.user


@router.get("/me", response_model=UserSafeDetails)
async def me(
    current_user: UserSafeDetails = Depends(get_current_user),
) -> UserSafeDetails:
    return current_user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> Response:
    session_token = request.cookies.get(SESSION_COOKIE_NAME)
    demo_token = request.cookies.get(DEMO_COOKIE_NAME)
    try:
        secure = settings.get_session_cookie_secure()
        if session_token:
            _require_csrf(request)
            await revoke_current_session(session_token, session)
        if demo_token:
            _require_csrf(request)
            await end_demo_session(demo_token, session)
    except ConfigurationError as error:
        raise _configuration_http_exception() from error

    _clear_session_cookies(response, secure)
    response.delete_cookie(
        key=DEMO_COOKIE_NAME,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )
    response.headers["Cache-Control"] = "no-store"
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.post(
    "/register",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    payload: RegisterRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
    email_service: BaseEmailService = Depends(get_email_service),
    limiter: PersistentRateLimiter = Depends(get_rate_limiter),
) -> RegisterResponse:
    try:
        return await register_account(
            payload,
            request,
            session,
            email_service,
            limiter,
        )
    except RateLimitExceeded as error:
        raise _rate_limit_http_exception(error) from error
    except RateLimitSubjectError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The request could not be processed.",
        ) from error
    except (ConfigurationError, EmailConfigurationError) as error:
        raise _configuration_http_exception() from error
    except DuplicateAccountError as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The username or email address cannot be registered.",
        ) from error
    except RegistrationEmailDeliveryError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "The account was created, but its verification email could not "
                "be sent. Request a verification resend later."
            ),
        ) from error


@router.post(
    "/verify-email",
    response_model=VerifyEmailResponse,
    status_code=status.HTTP_200_OK,
)
async def verify_email(
    payload: VerifyEmailRequest,
    session: AsyncSession = Depends(get_db),
) -> VerifyEmailResponse:
    try:
        await verify_account_email(payload.email, payload.code, session)
    except ConfigurationError as error:
        raise _configuration_http_exception() from error
    except InvalidVerificationCodeError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The verification code is invalid or expired.",
        ) from error
    return VerifyEmailResponse()


@router.post(
    "/resend-verification",
    response_model=ResendVerificationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def resend_verification(
    payload: ResendVerificationRequest,
    session: AsyncSession = Depends(get_db),
    email_service: BaseEmailService = Depends(get_email_service),
    limiter: PersistentRateLimiter = Depends(get_rate_limiter),
) -> ResendVerificationResponse:
    try:
        await resend_verification_email(
            payload.email,
            session,
            email_service,
            limiter,
        )
    except RateLimitExceeded as error:
        raise _rate_limit_http_exception(error) from error
    except (ConfigurationError, EmailConfigurationError) as error:
        raise _configuration_http_exception() from error
    return ResendVerificationResponse()


@router.post(
    "/forgot-password",
    response_model=ForgotPasswordResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_db),
    email_service: BaseEmailService = Depends(get_email_service),
    limiter: PersistentRateLimiter = Depends(get_rate_limiter),
) -> ForgotPasswordResponse:
    try:
        delivery = await request_password_reset(
            payload.email,
            request,
            session,
            email_service,
            limiter,
        )
    except RateLimitExceeded as error:
        raise _rate_limit_http_exception(error) from error
    except RateLimitSubjectError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The request could not be processed.",
        ) from error
    except (ConfigurationError, EmailConfigurationError) as error:
        raise _configuration_http_exception() from error
    if delivery is not None:
        background_tasks.add_task(
            deliver_password_reset_email,
            email_service,
            delivery,
        )
    return ForgotPasswordResponse()


@router.post(
    "/reset-password",
    response_model=ResetPasswordResponse,
    status_code=status.HTTP_200_OK,
)
async def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
    limiter: PersistentRateLimiter = Depends(get_rate_limiter),
) -> ResetPasswordResponse:
    try:
        await reset_account_password(
            payload.email,
            payload.reset_code,
            payload.new_password,
            request,
            session,
            limiter,
        )
    except RateLimitExceeded as error:
        raise _rate_limit_http_exception(error) from error
    except RateLimitSubjectError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The request could not be processed.",
        ) from error
    except ConfigurationError as error:
        raise _configuration_http_exception() from error
    except InvalidPasswordResetError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset code is invalid or expired.",
        ) from error
    return ResetPasswordResponse()
