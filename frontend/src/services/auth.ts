import { api } from './apiClient';

export type Role = 'viewer' | 'editor' | 'admin';

export interface User {
  id: string;
  username: string;
  role: Role;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: User;
}

export const ROLE_RANK: Record<Role, number> = { viewer: 1, editor: 2, admin: 3 };

export function hasRole(user: User | null, minimum: Role): boolean {
  return !!user && ROLE_RANK[user.role] >= ROLE_RANK[minimum];
}

export async function loginRequest(username: string, password: string): Promise<TokenResponse> {
  const res = await api.post<TokenResponse>('/auth/login', { username, password });
  return res.data;
}

export async function refreshRequest(): Promise<TokenResponse> {
  const res = await api.post<TokenResponse>('/auth/refresh');
  return res.data;
}

export async function logoutRequest(): Promise<void> {
  await api.post('/auth/logout');
}

export async function meRequest(): Promise<User> {
  const res = await api.get<User>('/auth/me');
  return res.data;
}
