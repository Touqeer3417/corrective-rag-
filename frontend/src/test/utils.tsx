import { ReactElement } from 'react';
import { render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { AxiosError, AxiosHeaders, InternalAxiosRequestConfig } from 'axios';
import { ToastProvider } from '../components/ToastProvider';
import { api } from '../services/apiClient';
import { User } from '../services/auth';
import { useAuthStore } from '../stores/authStore';
import { useDocumentStore } from '../stores/documentStore';

export type MockResponse = { status?: number; data?: unknown; headers?: Record<string, string> } | 'network' | 'timeout';
export type MockHandler = (config: InternalAxiosRequestConfig) => MockResponse | Promise<MockResponse>;

/** Replace the axios transport so tests exercise the real client (interceptors, error mapping). */
export function mockApi(handler: MockHandler): { calls: InternalAxiosRequestConfig[] } {
  const calls: InternalAxiosRequestConfig[] = [];
  api.defaults.adapter = async (config) => {
    calls.push(config);
    const result = await handler(config);
    if (result === 'network') throw new AxiosError('Network Error', 'ERR_NETWORK', config);
    if (result === 'timeout') throw new AxiosError('timeout of 30000ms exceeded', 'ECONNABORTED', config);
    const status = result.status ?? 200;
    const response = { data: result.data, status, statusText: String(status), headers: new AxiosHeaders(result.headers), config };
    if (status >= 400) throw new AxiosError(`Request failed with status code ${status}`, 'ERR_BAD_REQUEST', config, null, response);
    return response;
  };
  return { calls };
}

export function signIn(role: User['role'] = 'admin'): User {
  const user: User = { id: 'u1', username: 'alice', role };
  useAuthStore.setState({ status: 'authenticated', user, token: 'test-token', expiresAt: Date.now() + 3_600_000, notice: null });
  return user;
}

export function resetStores(): void {
  useAuthStore.setState({ status: 'anonymous', user: null, token: null, expiresAt: null, notice: null });
  useDocumentStore.setState({ documents: [], total: 0, loading: false, error: null, loaded: false });
}

export function renderWithProviders(ui: ReactElement, { route = '/' }: { route?: string } = {}) {
  return render(
    <MemoryRouter initialEntries={[route]}>
      <ToastProvider>{ui}</ToastProvider>
    </MemoryRouter>,
  );
}

export function doc(overrides: Record<string, unknown> = {}) {
  return {
    document_id: 'd1',
    filename: 'f.pdf',
    original_name: 'handbook.pdf',
    file_type: 'pdf',
    file_size: 1000,
    status: 'indexed',
    chunk_count: 12,
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
    ...overrides,
  };
}
