from fastapi import APIRouter, HTTPException, Request, status

from app.api.dependencies import CurrentAgent, DbSession, get_request_settings
from app.schemas.subject_token import SubjectTokenCreateRequest, SubjectTokenResponse
from app.services.subject_token_service import (
    SubjectTokenNamespaceNotFoundError,
    SubjectTokenPermissionDeniedError,
    SubjectTokenRequestError,
    issue_subject_token_for_agent,
)

router = APIRouter(prefix="/subject-tokens", tags=["subject-tokens"])


@router.post(
    "",
    response_model=SubjectTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_subject_token(
    payload: SubjectTokenCreateRequest,
    request: Request,
    agent_ctx: CurrentAgent,
    db: DbSession,
) -> SubjectTokenResponse:
    """Issue a short-lived customer-scoped token for an authenticated agent API key.

    The caller must be the trusted application backend: it authenticates its own end
    users and asserts their `subject_id` here. The minted token never contains the
    application API key and cannot exceed the agent's namespace permissions.
    """
    settings = get_request_settings(request)
    try:
        issued = await issue_subject_token_for_agent(
            db,
            settings,
            agent=agent_ctx.agent,
            api_key=agent_ctx.api_key,
            subject_id=payload.subject_id,
            namespace_ids=payload.namespace_ids,
            operations=payload.operations,
            include_shared=payload.include_shared,
            ttl_seconds=payload.ttl_seconds,
        )
    except SubjectTokenRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except SubjectTokenNamespaceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Namespace not found",
        ) from exc
    except SubjectTokenPermissionDeniedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    return SubjectTokenResponse(
        subject_token=issued.subject_token,
        subject_id=issued.subject_id,
        application_id=issued.application_id,
        agent_id=issued.agent_id,
        api_key_id=issued.api_key_id,
        namespace_ids=list(issued.namespace_ids),
        operations=list(issued.operations),
        include_shared=issued.include_shared,
        issued_at=issued.issued_at,
        expires_at=issued.expires_at,
        expires_in=issued.expires_in,
    )
