import axios, { AxiosError } from 'axios';

export type ApiErrorKind = 'network' | 'timeout' | 'http' | 'aborted' | 'interrupted';

/** Every failure of an API call is normalised into this one type. */
export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number | null;
  readonly code: string;
  readonly requestId?: string;
  readonly retryAfter?: number;
  /** Server message when it is safe/meant for users (4xx); undefined otherwise. */
  readonly serverMessage?: string;

  constructor(init: {
    kind: ApiErrorKind;
    status?: number | null;
    code?: string;
    requestId?: string;
    retryAfter?: number;
    serverMessage?: string;
    message?: string;
  }) {
    super(init.message ?? init.serverMessage ?? init.kind);
    this.name = 'ApiError';
    this.kind = init.kind;
    this.status = init.status ?? null;
    this.code = init.code ?? init.kind;
    this.requestId = init.requestId;
    this.retryAfter = init.retryAfter;
    this.serverMessage = init.serverMessage;
  }

  get isUnauthorized(): boolean {
    return this.status === 401;
  }

  /** A message that is always safe and useful to show to an end user. */
  get userMessage(): string {
    switch (this.kind) {
      case 'network':
        return "Can't reach the server. Check your connection and try again.";
      case 'timeout':
        return 'The request took too long. Please try again.';
      case 'interrupted':
        return 'The connection was interrupted before the response finished.';
      case 'aborted':
        return 'The request was cancelled.';
      default:
        break;
    }
    if (this.status === 401) return this.serverMessage ?? 'Your session has expired. Please sign in again.';
    if (this.status === 403) return "You don't have permission to do that.";
    if (this.status === 429) {
      if (this.code === 'budget_exceeded' && this.serverMessage) return this.serverMessage;
      const wait = this.retryAfter ? ` Please wait ${this.retryAfter}s and try again.` : ' Please wait a moment and try again.';
      return `Too many requests.${wait}`;
    }
    if (this.status !== null && this.status >= 500) {
      const reference = this.requestId ? ` (reference ${this.requestId})` : '';
      return `The server had a problem. Please try again in a moment${reference}.`;
    }
    return this.serverMessage ?? 'Something went wrong. Please try again.';
  }
}

interface ErrorBody {
  detail?: unknown;
  code?: string;
  request_id?: string;
}

/** Extract a human readable message from FastAPI's `detail` (string or validation error list). */
export function messageFromDetail(detail: unknown): string | undefined {
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => (item && typeof item === 'object' && 'msg' in item ? String((item as { msg: unknown }).msg) : ''))
      .filter(Boolean);
    return parts.length ? parts.join('; ') : undefined;
  }
  return undefined;
}

export function apiErrorFromResponse(status: number, body: unknown, headers?: Record<string, unknown>): ApiError {
  const data = (body && typeof body === 'object' ? body : {}) as ErrorBody;
  const retryHeader = headers?.['retry-after'];
  const retryAfter = retryHeader !== undefined ? Number.parseInt(String(retryHeader), 10) : undefined;
  return new ApiError({
    kind: 'http',
    status,
    code: data.code ?? `http_${status}`,
    requestId: data.request_id,
    retryAfter: Number.isFinite(retryAfter) ? retryAfter : undefined,
    // 5xx bodies are generic by design; only surface server text for client errors.
    serverMessage: status < 500 ? messageFromDetail(data.detail) : undefined,
  });
}

/** Normalise anything thrown by axios/fetch into an ApiError. */
export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error;
  if (axios.isCancel(error)) return new ApiError({ kind: 'aborted' });
  if (axios.isAxiosError(error)) {
    const err = error as AxiosError;
    if (err.response) {
      return apiErrorFromResponse(err.response.status, err.response.data, err.response.headers as Record<string, unknown>);
    }
    if (err.code === 'ECONNABORTED' || err.code === 'ETIMEDOUT') return new ApiError({ kind: 'timeout' });
    return new ApiError({ kind: 'network' });
  }
  if (error instanceof DOMException && error.name === 'AbortError') return new ApiError({ kind: 'aborted' });
  if (error instanceof TypeError) return new ApiError({ kind: 'network' }); // fetch() network failure
  return new ApiError({ kind: 'http', message: 'Unexpected error' });
}

/** Convenience for catch blocks. */
export function errorMessage(error: unknown): string {
  return toApiError(error).userMessage;
}
