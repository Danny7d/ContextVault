from fastapi import APIRouter, HTTPException, Request, Response, status

from app.api.dependencies import (
    CsrfAuth,
    CurrentAuth,
    DbSession,
    clear_auth_cookies,
    get_request_settings,
    set_auth_cookies,
    set_csrf_cookie,
    validate_request_origin,
)
from app.schemas.auth import (
    AuthSessionResponse,
    LogoutResponse,
    UserLoginRequest,
    UserRegisterRequest,
    UserResponse,
)
from app.services.auth_service import (
    EmailAlreadyRegisteredError,
    InvalidCredentialsError,
    authenticate_user,
    ensure_csrf_token_for_session,
    register_user,
    revoke_session,
)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    response_model=AuthSessionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    payload: UserRegisterRequest,
    request: Request,
    response: Response,
    db: DbSession,
) -> AuthSessionResponse:
    """Register a new control-plane user and establish an authenticated session."""
    settings = get_request_settings(request)
    validate_request_origin(request, settings)

    try:
        user, user_session, raw_session_token, raw_csrf_token = await register_user(
            db,
            settings,
            email=str(payload.email),
            password=payload.password,
        )
    except EmailAlreadyRegisteredError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        ) from exc

    set_auth_cookies(
        response,
        settings,
        raw_session_token=raw_session_token,
        raw_csrf_token=raw_csrf_token,
    )
    return AuthSessionResponse(
        user=UserResponse.model_validate(user),
        csrf_token=raw_csrf_token,
        session_expires_at=user_session.expires_at,
    )


@router.post("/login", response_model=AuthSessionResponse, status_code=status.HTTP_200_OK)
async def login(
    payload: UserLoginRequest,
    request: Request,
    response: Response,
    db: DbSession,
) -> AuthSessionResponse:
    """Authenticate an existing user and issue a new opaque session cookie."""
    settings = get_request_settings(request)
    validate_request_origin(request, settings)

    try:
        user, user_session, raw_session_token, raw_csrf_token = await authenticate_user(
            db,
            settings,
            email=str(payload.email),
            password=payload.password,
        )
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        ) from exc

    set_auth_cookies(
        response,
        settings,
        raw_session_token=raw_session_token,
        raw_csrf_token=raw_csrf_token,
    )
    return AuthSessionResponse(
        user=UserResponse.model_validate(user),
        csrf_token=raw_csrf_token,
        session_expires_at=user_session.expires_at,
    )


@router.post("/logout", response_model=LogoutResponse, status_code=status.HTTP_200_OK)
async def logout(
    request: Request,
    response: Response,
    auth: CsrfAuth,
    db: DbSession,
) -> LogoutResponse:
    """Revoke the current server-side session and clear authentication cookies."""
    settings = get_request_settings(request)
    await revoke_session(db, user_session=auth.session)
    clear_auth_cookies(response, settings)
    return LogoutResponse(detail="Logged out")


@router.get("/me", response_model=AuthSessionResponse, status_code=status.HTTP_200_OK)
async def get_current_session_user(
    request: Request,
    response: Response,
    auth: CurrentAuth,
    db: DbSession,
) -> AuthSessionResponse:
    """Return the currently authenticated user and ensure a valid CSRF token is available."""
    settings = get_request_settings(request)
    cookie_csrf = request.cookies.get(settings.CSRF_COOKIE_NAME)
    csrf_token, rotated = await ensure_csrf_token_for_session(
        db,
        user_session=auth.session,
        cookie_csrf=cookie_csrf,
    )
    if rotated:
        set_csrf_cookie(response, settings, raw_csrf_token=csrf_token)

    return AuthSessionResponse(
        user=UserResponse.model_validate(auth.user),
        csrf_token=csrf_token,
        session_expires_at=auth.session.expires_at,
    )
