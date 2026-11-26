import { beforeEach, describe, expect, it, vi } from 'vitest';
import { api, configureApiClient } from '../services/apiClient';
import { ApiError, errorMessage, messageFromDetail, toApiError } from '../services/apiError';
import { mockApi } from '../test/utils';

async function failure(): Promise<ApiError> {
  try {
    await api.get('/x');
  } catch (error) {
    return error as ApiError;
  }
  throw new Error('expected the request to fail');
}

describe('API client error handling', () => {
  beforeEach(() => configureApiClient({ getToken: () => null, onUnauthorized: () => undefined }));

  it('turns a network failure into a friendly, classified error', async () => {
    mockApi(() => 'network');
    const error = await failure();
    expect(error).toBeInstanceOf(ApiError);
    expect(error.kind).toBe('network');
    expect(error.userMessage).toMatch(/can't reach the server/i);
  });

  it('reports timeouts distinctly', async () => {
    mockApi(() => 'timeout');
    const error = await failure();
    expect(error.kind).toBe('timeout');
    expect(error.userMessage).toMatch(/took too long/i);
  });

  it('shows server messages for client errors (413) but never for server errors (500)', async () => {
    mockApi(() => ({ status: 413, data: { detail: 'File exceeds the maximum size of 50 MB', code: 'payload_too_large' } }));
    expect((await failure()).userMessage).toBe('File exceeds the maximum size of 50 MB');

    mockApi(() => ({ status: 500, data: { detail: 'Internal server error', code: 'internal_error', request_id: 'abc123def456' } }));
    const serverError = await failure();
    expect(serverError.userMessage).toMatch(/server had a problem/i);
    expect(serverError.userMessage).toContain('abc123def456'); // quotable reference for support
    expect(serverError.status).toBe(500);
  });

  it('explains rate limits with the Retry-After value', async () => {
    mockApi(() => ({ status: 429, data: { detail: 'Too many', code: 'rate_limited' }, headers: { 'retry-after': '42' } }));
    const error = await failure();
    expect(error.retryAfter).toBe(42);
    expect(error.userMessage).toContain('42s');
  });

  it('flattens FastAPI validation errors into a readable sentence', async () => {
    mockApi(() => ({ status: 422, data: { detail: [{ loc: ['body', 'question'], msg: 'String should have at least 1 character', type: 'x' }], code: 'validation_error' } }));
    expect((await failure()).userMessage).toBe('String should have at least 1 character');
    expect(messageFromDetail({ not: 'supported' })).toBeUndefined();
  });

  it('maps 403 to a permission message', async () => {
    mockApi(() => ({ status: 403, data: { detail: 'This action requires the admin role.', code: 'forbidden' } }));
    expect((await failure()).userMessage).toMatch(/permission/i);
  });

  it('attaches the bearer token and signs the user out on 401 (except for the login call)', async () => {
    const onUnauthorized = vi.fn();
    configureApiClient({ getToken: () => 'tok-123', onUnauthorized });
    const { calls } = mockApi(() => ({ status: 401, data: { detail: 'Invalid or expired token', code: 'unauthorized' } }));

    await failure();
    expect(calls[0].headers.get('Authorization')).toBe('Bearer tok-123');
    expect(onUnauthorized).toHaveBeenCalledTimes(1);

    await api.post('/auth/login', {}).catch(() => undefined); // wrong credentials must NOT trigger a global sign-out
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it('never sends an Authorization header when signed out', async () => {
    const { calls } = mockApi(() => ({ data: {} }));
    await api.get('/x');
    expect(calls[0].headers.get('Authorization')).toBeFalsy();
  });

  it('normalises unknown thrown values', () => {
    expect(toApiError(new TypeError('Failed to fetch')).kind).toBe('network');
    expect(toApiError(new DOMException('aborted', 'AbortError')).kind).toBe('aborted');
    expect(errorMessage('weird')).toMatch(/something went wrong|unexpected/i);
  });
});
