import type {
  Agent,
  AgentListResponse,
  AgentNamespacePermission,
  AgentNamespacePermissionListResponse,
  ApiKey,
  ApiKeyCreateResponse,
  ApiKeyListResponse,
  Application,
  ApplicationListResponse,
  AuthSessionResponse,
  BrowseMemoriesParams,
  ControlMemoryListResponse,
  ControlMemorySearchRequest,
  CreateAgentInput,
  CreateApiKeyInput,
  CreateApplicationInput,
  CreateNamespaceInput,
  CreateProjectInput,
  DashboardSummary,
  LoginInput,
  LogoutResponse,
  MemorySearchResponse,
  Namespace,
  NamespaceListResponse,
  PermissionUpsertInput,
  Project,
  ProjectListResponse,
  RegisterInput,
  UpdateAgentInput,
  UpdateApiKeyMcpModeInput,
  UpdateApplicationInput,
  UpdateNamespaceInput,
  UsageLogListResponse,
  UsageLogsParams,
  UsageSummary,
} from "./types";

const DEFAULT_API_BASE_URL = "http://localhost:8000";
const CSRF_COOKIE_NAME = "cv_csrf";
const CSRF_HEADER_NAME = "X-CSRF-Token";
const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_BASE_URL ?? DEFAULT_API_BASE_URL
).replace(/\/+$/, "");

/**
 * In-memory CSRF token cache.
 *
 * Security notes:
 * - Session tokens live exclusively in HttpOnly cookies managed by the backend.
 * - CSRF tokens are kept in memory only (never in localStorage or sessionStorage)
 *   and are rehydrated from GET /v1/auth/me when needed across page reloads or
 *   separate-origin deployments.
 */
let inMemoryCsrfToken: string | null = null;

export class ApiClientError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly payload: unknown;

  constructor(status: number, detail: string, payload?: unknown) {
    super(detail);
    this.name = "ApiClientError";
    this.status = status;
    this.detail = detail;
    this.payload = payload;
  }
}

function readCookie(name: string): string | null {
  if (typeof document === "undefined" || !document.cookie) {
    return null;
  }
  const prefix = `${encodeURIComponent(name)}=`;
  for (const part of document.cookie.split(";")) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length));
    }
  }
  return null;
}

function extractErrorDetail(payload: unknown, fallback: string): string {
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = (payload as { detail: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) {
      return detail;
    }
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0];
      if (first && typeof first === "object" && "msg" in first) {
        return String((first as { msg: unknown }).msg);
      }
    }
  }
  return fallback;
}

interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  requiresCsrf?: boolean;
  signal?: AbortSignal;
}

async function resolveCsrfToken(): Promise<string | null> {
  if (inMemoryCsrfToken) {
    return inMemoryCsrfToken;
  }
  const fromCookie = readCookie(CSRF_COOKIE_NAME);
  if (fromCookie) {
    inMemoryCsrfToken = fromCookie;
    return fromCookie;
  }
  try {
    const session = await getMe();
    return session.csrf_token;
  } catch {
    return null;
  }
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method ?? "GET";
  const headers = new Headers();
  headers.set("Accept", "application/json");

  if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
  }

  const requiresCsrf = options.requiresCsrf ?? MUTATING_METHODS.has(method);
  if (requiresCsrf) {
    const csrfToken = await resolveCsrfToken();
    if (csrfToken) {
      headers.set(CSRF_HEADER_NAME, csrfToken);
    }
  }

  const response = await fetch(`${API_BASE_URL}${path}`, {
    method,
    headers,
    credentials: "include",
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    signal: options.signal,
  });

  if (response.status === 204) {
    return undefined as T;
  }

  let payload: unknown = null;
  const contentType = response.headers.get("content-type") ?? "";
  if (contentType.includes("application/json")) {
    payload = await response.json();
  }

  if (!response.ok) {
    throw new ApiClientError(
      response.status,
      extractErrorDetail(payload, `Request failed with status ${response.status}`),
      payload,
    );
  }

  return payload as T;
}

export async function register(input: RegisterInput): Promise<AuthSessionResponse> {
  const session = await request<AuthSessionResponse>("/v1/auth/register", {
    method: "POST",
    body: input,
    requiresCsrf: false,
  });
  inMemoryCsrfToken = session.csrf_token;
  return session;
}

export async function login(input: LoginInput): Promise<AuthSessionResponse> {
  const session = await request<AuthSessionResponse>("/v1/auth/login", {
    method: "POST",
    body: input,
    requiresCsrf: false,
  });
  inMemoryCsrfToken = session.csrf_token;
  return session;
}

export async function getMe(signal?: AbortSignal): Promise<AuthSessionResponse> {
  const session = await request<AuthSessionResponse>("/v1/auth/me", {
    method: "GET",
    requiresCsrf: false,
    signal,
  });
  inMemoryCsrfToken = session.csrf_token;
  return session;
}

export async function logout(): Promise<LogoutResponse> {
  const result = await request<LogoutResponse>("/v1/auth/logout", {
    method: "POST",
    requiresCsrf: true,
  });
  inMemoryCsrfToken = null;
  return result;
}

export async function listApplications(signal?: AbortSignal): Promise<ApplicationListResponse> {
  return request<ApplicationListResponse>("/v1/apps", {
    method: "GET",
    requiresCsrf: false,
    signal,
  });
}

export async function createApplication(
  input: CreateApplicationInput,
): Promise<Application> {
  return request<Application>("/v1/apps", {
    method: "POST",
    body: input,
    requiresCsrf: true,
  });
}

export async function getApplication(
  applicationId: string,
  signal?: AbortSignal,
): Promise<Application> {
  return request<Application>(`/v1/apps/${encodeURIComponent(applicationId)}`, {
    method: "GET",
    requiresCsrf: false,
    signal,
  });
}

export async function updateApplication(
  applicationId: string,
  input: UpdateApplicationInput,
): Promise<Application> {
  return request<Application>(`/v1/apps/${encodeURIComponent(applicationId)}`, {
    method: "PATCH",
    body: input,
    requiresCsrf: true,
  });
}

export async function deleteApplication(applicationId: string): Promise<void> {
  return request<void>(`/v1/apps/${encodeURIComponent(applicationId)}`, {
    method: "DELETE",
    requiresCsrf: true,
  });
}

export async function listNamespaces(
  applicationId: string,
  signal?: AbortSignal,
): Promise<NamespaceListResponse> {
  return request<NamespaceListResponse>(
    `/v1/apps/${encodeURIComponent(applicationId)}/namespaces`,
    {
      method: "GET",
      requiresCsrf: false,
      signal,
    },
  );
}

export async function createNamespace(
  applicationId: string,
  input: CreateNamespaceInput,
): Promise<Namespace> {
  return request<Namespace>(`/v1/apps/${encodeURIComponent(applicationId)}/namespaces`, {
    method: "POST",
    body: input,
    requiresCsrf: true,
  });
}

export async function getNamespace(
  namespaceId: string,
  signal?: AbortSignal,
): Promise<Namespace> {
  return request<Namespace>(`/v1/namespaces/${encodeURIComponent(namespaceId)}`, {
    method: "GET",
    requiresCsrf: false,
    signal,
  });
}

export async function updateNamespace(
  namespaceId: string,
  input: UpdateNamespaceInput,
): Promise<Namespace> {
  return request<Namespace>(`/v1/namespaces/${encodeURIComponent(namespaceId)}`, {
    method: "PATCH",
    body: input,
    requiresCsrf: true,
  });
}

export async function deleteNamespace(namespaceId: string): Promise<void> {
  return request<void>(`/v1/namespaces/${encodeURIComponent(namespaceId)}`, {
    method: "DELETE",
    requiresCsrf: true,
  });
}

export async function listAgents(
  applicationId: string,
  signal?: AbortSignal,
): Promise<AgentListResponse> {
  return request<AgentListResponse>(`/v1/apps/${encodeURIComponent(applicationId)}/agents`, {
    method: "GET",
    requiresCsrf: false,
    signal,
  });
}

export async function createAgent(
  applicationId: string,
  input: CreateAgentInput,
): Promise<Agent> {
  return request<Agent>(`/v1/apps/${encodeURIComponent(applicationId)}/agents`, {
    method: "POST",
    body: input,
    requiresCsrf: true,
  });
}

export async function listAppProjects(
  applicationId: string,
  signal?: AbortSignal,
): Promise<ProjectListResponse> {
  return request<ProjectListResponse>(
    `/v1/apps/${encodeURIComponent(applicationId)}/projects`,
    { method: "GET", requiresCsrf: false, signal },
  );
}

export async function createAppProject(
  applicationId: string,
  input: CreateProjectInput,
): Promise<Project> {
  return request<Project>(`/v1/apps/${encodeURIComponent(applicationId)}/projects`, {
    method: "POST",
    body: input,
    requiresCsrf: true,
  });
}

export async function getAgent(agentId: string, signal?: AbortSignal): Promise<Agent> {
  return request<Agent>(`/v1/agents/${encodeURIComponent(agentId)}`, {
    method: "GET",
    requiresCsrf: false,
    signal,
  });
}

export async function updateAgent(
  agentId: string,
  input: UpdateAgentInput,
): Promise<Agent> {
  return request<Agent>(`/v1/agents/${encodeURIComponent(agentId)}`, {
    method: "PATCH",
    body: input,
    requiresCsrf: true,
  });
}

export async function deleteAgent(agentId: string): Promise<void> {
  return request<void>(`/v1/agents/${encodeURIComponent(agentId)}`, {
    method: "DELETE",
    requiresCsrf: true,
  });
}

export async function listAgentPermissions(
  agentId: string,
  signal?: AbortSignal,
): Promise<AgentNamespacePermissionListResponse> {
  return request<AgentNamespacePermissionListResponse>(
    `/v1/agents/${encodeURIComponent(agentId)}/namespaces`,
    {
      method: "GET",
      requiresCsrf: false,
      signal,
    },
  );
}

export async function upsertAgentPermission(
  agentId: string,
  namespaceId: string,
  input: PermissionUpsertInput,
): Promise<AgentNamespacePermission> {
  return request<AgentNamespacePermission>(
    `/v1/agents/${encodeURIComponent(agentId)}/namespaces/${encodeURIComponent(namespaceId)}/permissions`,
    {
      method: "PUT",
      body: input,
      requiresCsrf: true,
    },
  );
}

export async function deleteAgentPermission(
  agentId: string,
  namespaceId: string,
): Promise<void> {
  return request<void>(
    `/v1/agents/${encodeURIComponent(agentId)}/namespaces/${encodeURIComponent(namespaceId)}/permissions`,
    {
      method: "DELETE",
      requiresCsrf: true,
    },
  );
}

export async function listAgentApiKeys(
  agentId: string,
  signal?: AbortSignal,
): Promise<ApiKeyListResponse> {
  return request<ApiKeyListResponse>(`/v1/agents/${encodeURIComponent(agentId)}/keys`, {
    method: "GET",
    requiresCsrf: false,
    signal,
  });
}

export async function createAgentApiKey(
  agentId: string,
  input: CreateApiKeyInput,
): Promise<ApiKeyCreateResponse> {
  return request<ApiKeyCreateResponse>(`/v1/agents/${encodeURIComponent(agentId)}/keys`, {
    method: "POST",
    body: input,
    requiresCsrf: true,
  });
}

export async function getApiKey(keyId: string, signal?: AbortSignal): Promise<ApiKey> {
  return request<ApiKey>(`/v1/keys/${encodeURIComponent(keyId)}`, {
    method: "GET",
    requiresCsrf: false,
    signal,
  });
}

export async function revokeApiKey(keyId: string): Promise<ApiKey> {
  return request<ApiKey>(`/v1/keys/${encodeURIComponent(keyId)}`, {
    method: "DELETE",
    requiresCsrf: true,
  });
}

export async function updateApiKeyMcpMode(
  keyId: string,
  input: UpdateApiKeyMcpModeInput,
): Promise<ApiKey> {
  return request<ApiKey>(`/v1/keys/${encodeURIComponent(keyId)}/mcp-mode`, {
    method: "PATCH",
    body: input,
    requiresCsrf: true,
  });
}

function buildQueryString(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") {
      search.set(key, String(value));
    }
  }
  const query = search.toString();
  return query ? `?${query}` : "";
}

export async function getDashboardSummary(
  signal?: AbortSignal,
): Promise<DashboardSummary> {
  return request<DashboardSummary>("/v1/control/dashboard", {
    method: "GET",
    requiresCsrf: false,
    signal,
  });
}

export async function browseControlMemories(
  params: BrowseMemoriesParams = {},
  signal?: AbortSignal,
): Promise<ControlMemoryListResponse> {
  const query = buildQueryString({
    application_id: params.application_id,
    namespace_id: params.namespace_id,
    subject_id: params.subject_id,
    tags: params.tags,
    status: params.status,
    created_after: params.created_after,
    created_before: params.created_before,
    limit: params.limit,
    offset: params.offset,
  });
  return request<ControlMemoryListResponse>(`/v1/control/memories${query}`, {
    method: "GET",
    requiresCsrf: false,
    signal,
  });
}

export async function searchControlMemories(
  input: ControlMemorySearchRequest,
  signal?: AbortSignal,
): Promise<MemorySearchResponse> {
  return request<MemorySearchResponse>("/v1/control/memories/search", {
    method: "POST",
    body: input,
    requiresCsrf: false,
    signal,
  });
}

export async function listUsageLogs(
  params: UsageLogsParams = {},
  signal?: AbortSignal,
): Promise<UsageLogListResponse> {
  const query = buildQueryString({
    application_id: params.application_id,
    agent_id: params.agent_id,
    status: params.status,
    created_after: params.created_after,
    created_before: params.created_before,
    limit: params.limit,
    offset: params.offset,
  });
  return request<UsageLogListResponse>(`/v1/control/usage${query}`, {
    method: "GET",
    requiresCsrf: false,
    signal,
  });
}

export async function getUsageSummary(
  params: Omit<UsageLogsParams, "limit" | "offset"> = {},
  signal?: AbortSignal,
): Promise<UsageSummary> {
  const query = buildQueryString({
    application_id: params.application_id,
    agent_id: params.agent_id,
    status: params.status,
    created_after: params.created_after,
    created_before: params.created_before,
  });
  return request<UsageSummary>(`/v1/control/usage/summary${query}`, {
    method: "GET",
    requiresCsrf: false,
    signal,
  });
}
