export interface User {
  id: string;
  email: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface AuthSessionResponse {
  user: User;
  csrf_token: string;
  session_expires_at: string;
}

export interface LogoutResponse {
  detail: string;
}

export interface RegisterInput {
  email: string;
  password: string;
}

export interface LoginInput {
  email: string;
  password: string;
}

export interface Application {
  id: string;
  user_id: string;
  name: string;
  slug: string;
  created_at: string;
  updated_at: string;
}

export interface ApplicationListResponse {
  items: Application[];
  total: number;
}

export interface CreateApplicationInput {
  name: string;
  slug?: string;
}

export interface UpdateApplicationInput {
  name?: string;
  slug?: string;
}

export interface Namespace {
  id: string;
  application_id: string;
  name: string;
  slug: string;
  description: string | null;
  created_at: string;
  updated_at: string;
}

export interface NamespaceListResponse {
  items: Namespace[];
  total: number;
}

export interface CreateNamespaceInput {
  name: string;
  slug?: string;
  description?: string | null;
}

export interface UpdateNamespaceInput {
  name?: string;
  slug?: string;
  description?: string | null;
}

export interface Agent {
  id: string;
  application_id: string;
  name: string;
  description: string | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface AgentListResponse {
  items: Agent[];
  total: number;
}

export interface CreateAgentInput {
  name: string;
  description?: string | null;
  is_active?: boolean;
}

export interface UpdateAgentInput {
  name?: string;
  description?: string | null;
  is_active?: boolean;
}

export interface AgentNamespacePermission {
  id: string;
  application_id: string;
  agent_id: string;
  namespace_id: string;
  namespace_name: string | null;
  namespace_slug: string | null;
  can_read: boolean;
  can_write: boolean;
  can_delete: boolean;
  created_at: string;
  updated_at: string;
}

export interface AgentNamespacePermissionListResponse {
  items: AgentNamespacePermission[];
  total: number;
}

export interface PermissionUpsertInput {
  can_read: boolean;
  can_write: boolean;
  can_delete: boolean;
}

export interface ApiKey {
  id: string;
  application_id: string;
  agent_id: string;
  name: string;
  key_prefix: string;
  last_used_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
  mcp_mode: "customer" | "developer";
  created_at: string;
}

export interface ApiKeyCreateResponse extends ApiKey {
  api_key: string;
}

export interface ApiKeyListResponse {
  items: ApiKey[];
  total: number;
}

export interface CreateApiKeyInput {
  name: string;
  expires_at?: string | null;
}

export interface UpdateApiKeyMcpModeInput {
  mcp_mode: "customer" | "developer";
}

export type ProjectStatus = "active" | "on_hold" | "completed" | "archived";

export interface Project {
  id: string;
  application_id: string;
  namespace_id: string;
  name: string;
  description: string | null;
  status: ProjectStatus;
  state_version: number;
  created_at: string;
  updated_at: string;
}

export interface ProjectListResponse {
  items: Project[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface CreateProjectInput {
  name: string;
  description?: string | null;
  status?: ProjectStatus;
}

export interface DashboardActivityItem {
  id: string;
  created_at: string;
  application_id: string;
  application_name: string;
  agent_id: string | null;
  agent_name: string | null;
  method: string;
  path: string;
  status_code: number;
  latency_ms: number;
}

export interface DashboardSummary {
  applications: number;
  namespaces: number;
  agents: number;
  active_agents: number;
  memories: number;
  api_keys: number;
  requests_24h: number;
  errors_24h: number;
  avg_latency_ms_24h: number | null;
  recent_activity: DashboardActivityItem[];
}

export type MemoryBrowseStatus = "all" | "active" | "expired" | "archived";

export interface ControlMemory {
  id: string;
  application_id: string;
  application_name: string;
  namespace_id: string;
  namespace_name: string;
  created_by_agent_id: string | null;
  subject_id: string | null;
  content: string;
  metadata: Record<string, unknown>;
  tags: string[];
  importance_score: number;
  version: number;
  expires_at: string | null;
  archived_at: string | null;
  is_expired: boolean;
  is_archived: boolean;
  created_at: string;
  updated_at: string;
}

export interface ControlMemoryListResponse {
  items: ControlMemory[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface BrowseMemoriesParams {
  application_id?: string;
  namespace_id?: string;
  subject_id?: string;
  tags?: string;
  status?: MemoryBrowseStatus;
  created_after?: string;
  created_before?: string;
  limit?: number;
  offset?: number;
}

export interface ControlMemorySearchRequest {
  query: string;
  application_id?: string | null;
  namespace_id?: string | null;
  subject_id?: string | null;
  tags?: string[] | null;
  created_after?: string | null;
  created_before?: string | null;
  limit?: number;
  offset?: number;
}

export interface MemorySearchResultItem {
  memory_id: string;
  namespace_id: string;
  subject_id: string | null;
  content: string;
  metadata: Record<string, unknown>;
  tags: string[];
  importance_score: number;
  created_at: string;
  updated_at: string;
  expires_at: string | null;
  relevance_score: number;
}

export interface MemorySearchResponse {
  query: string;
  items: MemorySearchResultItem[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface UsageLogItem {
  id: string;
  created_at: string;
  application_id: string;
  application_name: string;
  agent_id: string | null;
  agent_name: string | null;
  method: string;
  path: string;
  status_code: number;
  latency_ms: number;
}

export interface UsageLogListResponse {
  items: UsageLogItem[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface UsageSummary {
  total_requests: number;
  error_count: number;
  avg_latency_ms: number | null;
}

export interface UsageLogsParams {
  application_id?: string;
  agent_id?: string;
  status?: string;
  created_after?: string;
  created_before?: string;
  limit?: number;
  offset?: number;
}
