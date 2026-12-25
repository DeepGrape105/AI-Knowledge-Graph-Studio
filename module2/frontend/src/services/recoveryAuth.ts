import axios from 'axios';
import type { AuthUser } from '../auth';

interface AuthResponse {
  token: string;
  user: AuthUser;
}

const authClient = axios.create({ baseURL: '/api/auth', timeout: 15_000 });

export async function login(usernameOrEmail: string, password: string): Promise<AuthResponse> {
  const response = await authClient.post<AuthResponse>('/login', { usernameOrEmail, password });
  if (!response.data?.token) throw new Error('Auth did not return a token');
  return response.data;
}

export async function getCurrentUser(token: string): Promise<AuthUser> {
  const response = await authClient.get<AuthUser>('/me', {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!response.data?.id) throw new Error('Auth did not return a user ID');
  return response.data;
}
