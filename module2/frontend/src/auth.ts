import type { AxiosInstance } from 'axios';
import { isRecoveryMode } from './recoveryMode';

export interface AuthUser {
  id: string
  username: string
  email: string
}

const TOKEN_KEY = 'knote_auth_token'

export const authStorage = {
  getToken: (): string | null => {
    if (isRecoveryMode) {
      // Never consume a portal URL token or a legacy persistent token in recovery.
      return sessionStorage.getItem(TOKEN_KEY)
    }
    // 优先从 URL 参数获取（从门户跳转时可能带 token）
    const params = new URLSearchParams(window.location.search)
    const urlToken = params.get('token')
    if (urlToken) {
      sessionStorage.setItem(TOKEN_KEY, urlToken)
      localStorage.setItem(TOKEN_KEY, urlToken)
      const cleanUrl = window.location.pathname
      window.history.replaceState({}, '', cleanUrl)
      return urlToken
    }
    return sessionStorage.getItem(TOKEN_KEY) || localStorage.getItem(TOKEN_KEY)
  },

  setToken: (token: string) => {
    sessionStorage.setItem(TOKEN_KEY, token)
    if (!isRecoveryMode) localStorage.setItem(TOKEN_KEY, token)
  },

  removeToken: () => {
    sessionStorage.removeItem(TOKEN_KEY)
    if (!isRecoveryMode) localStorage.removeItem(TOKEN_KEY)
  },
}

export function getAuthToken(): string | null {
  return authStorage.getToken()
}

export function setAuthToken(token: string): void {
  authStorage.setToken(token)
}

export function clearAuthToken(): void {
  authStorage.removeToken()
}

export function setupAuthInterceptor(axiosInstance: AxiosInstance, _onUnauthorized: () => void) {
  axiosInstance.interceptors.request.use(config => {
    const token = authStorage.getToken()
    if (token) config.headers.set('Authorization', `Bearer ${token}`)
    return config
  })
}
