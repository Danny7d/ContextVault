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
