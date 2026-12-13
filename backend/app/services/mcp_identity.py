import asyncio
import hashlib
import ipaddress
import json
import logging
import socket
import time
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from urllib.parse import urlparse
from uuid import UUID

import httpx
import jwt
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings
from app.models.agent import Agent, ApiKey
from app.models.mcp_integration import McpIntegration
from app.models.user import Application, User
from app.services.machine_auth_service import (
    InvalidApiKeyError,
    RateLimitStatus,
    authenticate_agent_api_key,
    enforce_agent_rate_limit,
)
from app.services.subject_token_service import (
    InvalidSubjectTokenError,
    SubjectScope,
    verify_subject_token,
)

logger = logging.getLogger(__name__)
MAX_EXTERNAL_TOKEN_BYTES = 16384
MAX_JWKS_BYTES = 1024 * 1024
JWKS_CACHE_TTL_SECONDS = 300
ALLOWED_JWT_ALGORITHMS = ("RS256", "ES256")
MCP_RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource/mcp"


class PinnedPublicHttpsTransport(httpx.AsyncBaseTransport):
    """Resolve public JWKS hosts once and connect to that validated address."""

    def __init__(self, *, limits: httpx.Limits | None = None) -> None:
        self._transport = httpx.AsyncHTTPTransport(
            trust_env=False,
            retries=0,
            limits=limits or httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        parsed = urlparse(str(request.url))
        host = parsed.hostname
        if parsed.scheme != "https" or not host:
            raise httpx.UnsupportedProtocol("JWKS requests require HTTPS")
        addresses = await _resolve_public_addresses(host, parsed.port or 443)
        destination = addresses[0]
        authority = host if parsed.port in (None, 443) else f"{host}:{parsed.port}"
        request.headers["host"] = authority
        request.extensions["sni_hostname"] = host
        request.url = request.url.copy_with(host=destination)
        return await self._transport.handle_async_request(request)

    async def aclose(self) -> None:
        await self._transport.aclose()


async def _resolve_public_addresses(host: str, port: int) -> list[str]:
    if host.endswith((".localhost", ".local", ".internal")) or host in {
        "localhost",
        "metadata.google.internal",
    }:
        raise ValueError("JWKS endpoint is not a public destination")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not literal.is_global:
            raise ValueError("JWKS endpoint is not a public destination")
        return [str(literal)]

    loop = asyncio.get_running_loop()
    results = await asyncio.wait_for(
        loop.getaddrinfo(host, port, type=socket.SOCK_STREAM),
        timeout=3.0,
    )
    addresses = list(dict.fromkeys(item[4][0] for item in results))
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ValueError("JWKS endpoint resolved to a non-public destination")
    return addresses


@dataclass(frozen=True)
class McpPrincipal:
    integration_id: UUID | None
    application_id: UUID
    agent_id: UUID
    api_key_id: UUID
    subject_id: str
    oauth_scopes: frozenset[str]
    shared_memory_read: bool
    api_key_mode: str | None = None
    subject_scope: SubjectScope | None = None
    app: object | None = None


_current_principal: ContextVar[McpPrincipal | None] = ContextVar(
    "contextvault_mcp_principal", default=None
)


def current_mcp_principal() -> McpPrincipal:
    principal = _current_principal.get()
    if principal is None:
        raise RuntimeError("MCP identity is unavailable outside an authenticated HTTP request")
    return principal


def set_mcp_principal(principal: McpPrincipal) -> Token[McpPrincipal | None]:
    return _current_principal.set(principal)


def reset_mcp_principal(token: Token[McpPrincipal | None]) -> None:
    _current_principal.reset(token)


class McpInsufficientScopeError(Exception):
    """A verified bearer token lacks an integration-required OAuth scope."""


class ExternalJwtVerifier:
    """Issuer-configured JWT verifier with bounded, short-lived JWKS caching."""

    def __init__(self, http_client: httpx.AsyncClient) -> None:
        self.http_client = http_client
        self._jwks_cache: dict[str, tuple[float, list[dict[str, object]]]] = {}
        self._jwks_locks: dict[str, asyncio.Lock] = {}

    async def _load_jwks(self, uri: str, *, force_refresh: bool = False) -> list[dict[str, object]]:
        cached = self._jwks_cache.get(uri)
        if not force_refresh and cached is not None and cached[0] > time.monotonic():
            return cached[1]

        lock = self._jwks_locks.setdefault(uri, asyncio.Lock())
        async with lock:
            cached = self._jwks_cache.get(uri)
            if not force_refresh and cached is not None and cached[0] > time.monotonic():
                return cached[1]
            async with self.http_client.stream("GET", uri) as response:
                response.raise_for_status()
                content_length = response.headers.get("content-length")
                if content_length and int(content_length) > MAX_JWKS_BYTES:
                    raise ValueError("JWKS response is too large")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_JWKS_BYTES:
                        raise ValueError("JWKS response is too large")
            document = json.loads(body)
            keys = document.get("keys") if isinstance(document, dict) else None
            if not isinstance(keys, list) or not keys or len(keys) > 100:
                raise ValueError("Invalid JWKS document")
            normalized = [key for key in keys if isinstance(key, dict)]
            self._jwks_cache[uri] = (
                time.monotonic() + JWKS_CACHE_TTL_SECONDS,
                normalized,
            )
            return normalized

    async def verify(
        self,
        db: AsyncSession,
        settings: Settings,
        raw_token: str,
    ) -> tuple[McpPrincipal, McpIntegration, Agent, ApiKey, Application] | None:
        if not raw_token or len(raw_token.encode("utf-8")) > MAX_EXTERNAL_TOKEN_BYTES:
            return None
        try:
            header = jwt.get_unverified_header(raw_token)
            claims = jwt.decode(
                raw_token,
                options={
                    "verify_signature": False,
                    "verify_exp": False,
                    "verify_nbf": False,
                    "verify_iat": False,
                    "verify_aud": False,
                    "verify_iss": False,
                },
            )
        except (jwt.PyJWTError, UnicodeError):
            return None

        algorithm = header.get("alg")
        key_id = header.get("kid")
        issuer = claims.get("iss")
        raw_audiences = claims.get("aud")
        if (
            algorithm not in ALLOWED_JWT_ALGORITHMS
            or not isinstance(key_id, str)
            or not key_id
            or len(key_id) > 256
            or not isinstance(issuer, str)
            or not issuer
            or header.get("crit")
        ):
            return None
        if isinstance(raw_audiences, str):
            audiences = {raw_audiences}
        elif isinstance(raw_audiences, list) and all(
            isinstance(item, str) for item in raw_audiences
        ):
            audiences = set(raw_audiences)
        else:
            return None

        candidates = (
            await db.execute(
                select(McpIntegration, Agent, ApiKey, Application, User)
                .join(Agent, Agent.id == McpIntegration.agent_id)
                .join(ApiKey, ApiKey.id == McpIntegration.api_key_id)
                .join(Application, Application.id == McpIntegration.application_id)
                .join(User, User.id == Application.user_id)
                .where(
                    McpIntegration.issuer_url == issuer,
                    McpIntegration.audience.in_(audiences),
                    McpIntegration.is_active.is_(True),
                )
            )
        ).all()

        insufficient_scope = False
        for integration, agent, api_key, application, owner in candidates:
            try:
                jwks = await self._load_jwks(integration.jwks_uri)
                key = self._select_key(jwks, key_id=key_id, algorithm=algorithm)
                if key is None:
                    jwks = await self._load_jwks(integration.jwks_uri, force_refresh=True)
                    key = self._select_key(jwks, key_id=key_id, algorithm=algorithm)
                if key is None:
                    continue
                verified = jwt.decode(
                    raw_token,
                    key=key,
                    algorithms=[algorithm],
                    issuer=integration.issuer_url,
                    audience=integration.audience,
                    leeway=30,
                    options={"require": ["iss", "sub", "aud", "exp"]},
                )
            except (jwt.PyJWTError, httpx.HTTPError, ValueError, OSError, TimeoutError) as exc:
                logger.info(
                    "MCP bearer verification rejected integration_id=%s reason=%s",
                    integration.id,
                    type(exc).__name__,
                )
                continue

            now = datetime.now(UTC)
            if (
                not agent.is_active
                or not owner.is_active
                or api_key.revoked_at is not None
                or (api_key.expires_at is not None and api_key.expires_at <= now)
            ):
                continue

            token_scopes = _extract_scopes(verified)
            if not set(integration.required_scopes).issubset(token_scopes):
                insufficient_scope = True
                continue
            subject = verified.get("sub")
            if not isinstance(subject, str) or not subject.strip() or len(subject) > 512:
                continue
            tenant_value: str | None = None
            if integration.tenant_claim is not None:
                raw_tenant = verified.get(integration.tenant_claim)
                if not isinstance(raw_tenant, (str, int)) or isinstance(raw_tenant, bool):
                    continue
                tenant_value = str(raw_tenant).strip()
                if not tenant_value or len(tenant_value) > 512:
                    continue
            subject_id = _stable_subject_id(integration.issuer_url, tenant_value, subject)
            principal = McpPrincipal(
                integration_id=integration.id,
                application_id=integration.application_id,
                agent_id=integration.agent_id,
                api_key_id=integration.api_key_id,
                subject_id=subject_id,
                oauth_scopes=frozenset(token_scopes),
                shared_memory_read=integration.shared_memory_read,
            )
            return principal, integration, agent, api_key, application
        if insufficient_scope:
            raise McpInsufficientScopeError
        return None

    @staticmethod
    def _select_key(jwks: list[dict[str, object]], *, key_id: str, algorithm: str) -> object | None:
        matches = [
            key
            for key in jwks
            if key.get("kid") == key_id
            and key.get("alg", algorithm) == algorithm
            and key.get("use", "sig") == "sig"
        ]
        if len(matches) != 1:
            return None
        try:
            return jwt.PyJWK.from_dict(matches[0], algorithm=algorithm).key
        except (jwt.PyJWTError, TypeError, ValueError):
            return None


def _extract_scopes(claims: dict[str, object]) -> set[str]:
    raw_scope = claims.get("scope", claims.get("scp", ""))
    if isinstance(raw_scope, str):
        return {item for item in raw_scope.split() if item}
    if isinstance(raw_scope, list) and all(isinstance(item, str) for item in raw_scope):
        return set(raw_scope)
    return set()


def _stable_subject_id(issuer: str, tenant: str | None, subject: str) -> str:
    identity = json.dumps([issuer, tenant, subject], ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return f"mcp:v1:{digest}"


async def list_resource_metadata(db: AsyncSession, settings: Settings) -> dict[str, object]:
    rows = (
        await db.execute(
            select(McpIntegration.issuer_url, McpIntegration.required_scopes)
            .where(McpIntegration.is_active.is_(True))
            .order_by(McpIntegration.issuer_url)
        )
    ).all()
    issuers = sorted({row.issuer_url for row in rows})
    scopes = sorted({scope for row in rows for scope in (row.required_scopes or [])})
    if not settings.MCP_PUBLIC_URL:
        raise RuntimeError("MCP_PUBLIC_URL is not configured")
    return {
        "resource": settings.MCP_PUBLIC_URL,
        "authorization_servers": issuers,
        "scopes_supported": scopes,
        "bearer_methods_supported": ["header"],
    }


class McpIdentityMiddleware:
    """Authenticate every MCP HTTP exchange; stateless transport prevents session reuse."""

    def __init__(self, app: ASGIApp, *, fastapi_app: object) -> None:
        self.app = app
        self.fastapi_app = fastapi_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path", "").rstrip("/") != "/mcp":
            await self.app(scope, receive, send)
            return

        application = self.fastapi_app
        settings: Settings = application.state.settings
        if not settings.MCP_PUBLIC_URL:
            response = JSONResponse({"error": "mcp_not_configured"}, status_code=503)
            await response(scope, receive, send)
            return

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        auth_value = headers.get(b"authorization", b"").decode("latin-1")
        parts = auth_value.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            await self._unauthorized(send, scope)
            return

        session_factory = application.state.session_factory
        verifier: ExternalJwtVerifier = application.state.mcp_jwt_verifier
        principal: McpPrincipal | None = None
        try:
            async with session_factory() as db:
                verified = await verifier.verify(db, settings, parts[1])
                if verified is not None:
                    principal, integration, agent, api_key, application_record = verified
                else:
                    try:
                        application_record, agent, api_key = await authenticate_agent_api_key(
                            db, settings, raw_api_key=parts[1]
                        )
                    except InvalidApiKeyError:
                        await self._unauthorized(send, scope)
                        return
                    owner = await db.scalar(
                        select(User).where(User.id == application_record.user_id)
                    )
                    if owner is None or not owner.is_active:
                        await self._unauthorized(send, scope)
                        return
                    raw_subject_token = headers.get(b"x-subject-token")
                    subject_scope: SubjectScope | None = None
                    if raw_subject_token is None:
                        if api_key.mcp_mode == "customer":
                            await self._unauthorized(send, scope)
                            return
                    else:
                        try:
                            token_value = raw_subject_token.decode("latin-1").strip()
                            if not token_value:
                                raise InvalidSubjectTokenError("Invalid subject token")
                            subject_scope = verify_subject_token(
                                settings,
                                token_value,
                                application_id=application_record.id,
                                agent_id=agent.id,
                                api_key_id=api_key.id,
                            )
                        except (UnicodeError, InvalidSubjectTokenError):
                            await self._unauthorized(send, scope)
                            return
                    if api_key.mcp_mode not in {"customer", "developer"}:
                        await self._unauthorized(send, scope)
                        return
                    private_subject_id = f"mcp:developer:v1:{agent.id}"
                    principal = McpPrincipal(
                        integration_id=None,
                        application_id=application_record.id,
                        agent_id=agent.id,
                        api_key_id=api_key.id,
                        subject_id=(
                            subject_scope.subject_id
                            if subject_scope is not None
                            else private_subject_id
                        ),
                        oauth_scopes=frozenset(),
                        shared_memory_read=False,
                        api_key_mode=api_key.mcp_mode,
                        subject_scope=subject_scope,
                    )
                rate_status: RateLimitStatus | None = None
                if settings.AGENT_RATE_LIMIT_ENABLED:
                    rate_status = await enforce_agent_rate_limit(db, settings, agent_id=agent.id)
                    if not rate_status.allowed:
                        response = JSONResponse(
                            {"error": "rate_limit_exceeded"},
                            status_code=429,
                            headers={"Retry-After": str(rate_status.retry_after_seconds)},
                        )
                        await response(scope, receive, send)
                        return
                state = scope.setdefault("state", {})
                from app.api.dependencies import AgentContext

                agent_context = AgentContext(
                    application=application_record,
                    agent=agent,
                    api_key=api_key,
                    application_id=application_record.id,
                    agent_id=agent.id,
                    api_key_id=api_key.id,
                    rate_limit=rate_status,
                )
                state["agent_auth_context"] = agent_context
                if rate_status is not None:
                    state["rate_limit_status"] = rate_status
        except McpInsufficientScopeError:
            response = JSONResponse(
                {"error": "insufficient_scope"},
                status_code=403,
                headers={"WWW-Authenticate": 'Bearer error="insufficient_scope"'},
            )
            await response(scope, receive, send)
            return
        except Exception as exc:
            logger.warning("MCP authentication backend unavailable: %s", type(exc).__name__)
            response = JSONResponse({"error": "authentication_unavailable"}, status_code=503)
            await response(scope, receive, send)
            return

        if principal is None:
            await self._unauthorized(send, scope)
            return
        token = set_mcp_principal(replace(principal, app=application))
        try:
            await self.app(scope, receive, send)
        finally:
            reset_mcp_principal(token)

    async def _unauthorized(self, send: Send, scope: Scope) -> None:
        application = self.fastapi_app
        settings: Settings = application.state.settings
        resource = settings.MCP_PUBLIC_URL
        if not resource:
            response = JSONResponse({"error": "mcp_not_configured"}, status_code=503)
            await response(scope, _empty_receive, send)
            return
        parsed_resource = urlparse(resource)
        metadata_url = (
            f"{parsed_resource.scheme}://{parsed_resource.netloc}{MCP_RESOURCE_METADATA_PATH}"
        )
        response = JSONResponse(
            {"error": "invalid_token", "error_description": "Authentication required"},
            status_code=401,
            headers={
                "WWW-Authenticate": (
                    'Bearer error="invalid_token", error_description="Authentication required", '
                    f'resource_metadata="{metadata_url}"'
                )
            },
        )
        await response(scope, _empty_receive, send)


async def _empty_receive() -> Message:
    return {"type": "http.request", "body": b"", "more_body": False}
