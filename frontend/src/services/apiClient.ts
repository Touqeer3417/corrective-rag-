import axios, { AxiosInstance } from 'axios';
import { API_BASE_URL, REQUEST_TIMEOUT_MS } from '../config';
import { toApiError } from './apiError';

/**
 * The single HTTP client of the app: one base URL, one timeout policy, one error shape,
 * one place that attaches the bearer token. Pages and stores never talk to axios/fetch directly.
 */
let tokenGetter: () => string | null = () => null;
let unauthorizedHandler: (() => void) | null = null;

export function configureApiClient(options: { getToken: () => string | null; onUnauthorized: () => void }): void {
  tokenGetter = options.getToken;
  unauthorizedHandler = options.onUnauthorized;
}

export function authHeader(): Record<string, string> {
  const token = tokenGetter();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export function notifyUnauthorized(): void {
  unauthorizedHandler?.();
}

export const api: AxiosInstance = axios.create({
  baseURL: API_BASE_URL,
  timeout: REQUEST_TIMEOUT_MS,
  headers: { Accept: 'application/json' },
});

api.interceptors.request.use((config) => {
  const token = tokenGetter();
  if (token) config.headers.set('Authorization', `Bearer ${token}`);
  return config;
});

api.interceptors.response.use(
  (response) => response,
  (error) => {
    const apiError = toApiError(error);
    // An expired/revoked session anywhere signs the user out (except for the login call itself,
    // where 401 simply means "wrong credentials").
    const url = (error?.config?.url as string | undefined) ?? '';
    if (apiError.isUnauthorized && !url.endsWith('/auth/login')) notifyUnauthorized();
    return Promise.reject(apiError);
  },
);
