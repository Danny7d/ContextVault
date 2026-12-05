import uuid

from fastapi import APIRouter, HTTPException, Response, status

from app.api.dependencies import CsrfAuth, CurrentAuth, DbSession
from app.schemas.application import (
    ApplicationCreateRequest,
    ApplicationListResponse,
    ApplicationResponse,
    ApplicationUpdateRequest,
)
from app.services.application_service import (
    ApplicationNotFoundError,
    DuplicateApplicationSlugError,
    InvalidApplicationSlugError,
    create_application,
    delete_application,
    get_owned_application,
    list_applications,
    update_application,
)

router = APIRouter(prefix="/apps", tags=["applications"])


@router.post("", response_model=ApplicationResponse, status_code=status.HTTP_201_CREATED)
async def create_user_application(
    payload: ApplicationCreateRequest,
    auth: CsrfAuth,
    db: DbSession,
) -> ApplicationResponse:
    """Create a new application owned by the currently authenticated user."""
    try:
        app_record = await create_application(
            db,
            owner_id=auth.user.id,
            name=payload.name,
            slug=payload.slug,
        )
    except InvalidApplicationSlugError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except DuplicateApplicationSlugError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An application with this slug already exists",
        ) from exc

    return ApplicationResponse.model_validate(app_record)


@router.get("", response_model=ApplicationListResponse, status_code=status.HTTP_200_OK)
async def list_user_applications(
    auth: CurrentAuth,
    db: DbSession,
) -> ApplicationListResponse:
    """List applications owned by the currently authenticated user."""
    apps = await list_applications(db, owner_id=auth.user.id)
    return ApplicationListResponse(
        items=[ApplicationResponse.model_validate(item) for item in apps],
        total=len(apps),
    )


@router.get(
    "/{application_id}",
    response_model=ApplicationResponse,
    status_code=status.HTTP_200_OK,
)
async def get_user_application(
    application_id: uuid.UUID,
    auth: CurrentAuth,
    db: DbSession,
) -> ApplicationResponse:
    """Retrieve one application owned by the authenticated user."""
    try:
        app_record = await get_owned_application(
            db,
            owner_id=auth.user.id,
            application_id=application_id,
        )
    except ApplicationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found",
        ) from exc

    return ApplicationResponse.model_validate(app_record)


@router.patch(
    "/{application_id}",
    response_model=ApplicationResponse,
    status_code=status.HTTP_200_OK,
)
async def update_user_application(
    application_id: uuid.UUID,
    payload: ApplicationUpdateRequest,
    auth: CsrfAuth,
    db: DbSession,
) -> ApplicationResponse:
    """Update an owned application's name or slug."""
    try:
        app_record = await update_application(
            db,
            owner_id=auth.user.id,
            application_id=application_id,
            name=payload.name,
            slug=payload.slug,
            fields_set=payload.model_fields_set,
        )
    except ApplicationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found",
        ) from exc
    except DuplicateApplicationSlugError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An application with this slug already exists",
        ) from exc

    return ApplicationResponse.model_validate(app_record)


@router.delete("/{application_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user_application(
    application_id: uuid.UUID,
    auth: CsrfAuth,
    db: DbSession,
) -> Response:
    """Delete an owned application and cascade its database children."""
    try:
        await delete_application(
            db,
            owner_id=auth.user.id,
            application_id=application_id,
        )
    except ApplicationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found",
        ) from exc

    return Response(status_code=status.HTTP_204_NO_CONTENT)
