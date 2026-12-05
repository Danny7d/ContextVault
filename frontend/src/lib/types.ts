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
