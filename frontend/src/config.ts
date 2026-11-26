/**
 * Runtime configuration (build-time Vite env, no secrets).
 *
 * VITE_API_URL            Base URL of the API. Defaults to the same-origin path "/api/v1" which is
 *                         what the production Nginx image and `vite dev` (proxy) both serve, so no
 *                         CORS is involved. Set it to an absolute URL for a split deployment
 *                         (e.g. Vercel -> separate API host); that origin must be in the backend's
 *                         CORS_ORIGINS.
 * VITE_REQUEST_TIMEOUT_MS Default per-request timeout.
 *
 * NOTE: everything prefixed VITE_ is embedded in the public JavaScript bundle. Never put API keys or
 * other secrets in these variables - authentication is done with per-user login tokens.
 */
const env = import.meta.env as Record<string, string | undefined>;

function positiveNumber(value: string | undefined, fallback: number): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}

export const API_BASE_URL: string = (env.VITE_API_URL || '/api/v1').replace(/\/+$/, '');
export const REQUEST_TIMEOUT_MS = positiveNumber(env.VITE_REQUEST_TIMEOUT_MS, 30_000);
export const UPLOAD_TIMEOUT_MS = positiveNumber(env.VITE_UPLOAD_TIMEOUT_MS, 120_000);
/** Abort a chat stream that produces no data at all for this long. */
export const STREAM_IDLE_TIMEOUT_MS = positiveNumber(env.VITE_STREAM_IDLE_TIMEOUT_MS, 60_000);
/** Client-side pre-check only; the server enforces the real limits. */
export const MAX_UPLOAD_MB = positiveNumber(env.VITE_MAX_FILE_MB, 50);
export const ALLOWED_EXTENSIONS = ['pdf', 'docx', 'txt', 'md'] as const;
/** How often the document list refreshes while something is still being indexed. */
export const DOCUMENT_POLL_MS = positiveNumber(env.VITE_DOCUMENT_POLL_MS, 3_000);
