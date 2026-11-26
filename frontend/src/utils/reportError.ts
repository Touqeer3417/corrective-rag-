/**
 * Single hook point for unexpected UI crashes.
 *
 * Always logs to the console (these are bugs, not expected failures). If VITE_ERROR_REPORT_URL is set at
 * build time the details are also sent there with `navigator.sendBeacon` (fire-and-forget); wire it to
 * your error tracker / log collector. No user content or tokens are included.
 */
export function reportClientError(error: unknown, componentStack?: string | null, scope = 'app'): void {
  const err = error instanceof Error ? error : new Error(String(error));
  // eslint-disable-next-line no-console
  console.error(`[ui-error:${scope}]`, err, componentStack ?? '');

  const url = (import.meta.env as Record<string, string | undefined>).VITE_ERROR_REPORT_URL;
  if (!url || typeof navigator === 'undefined' || typeof navigator.sendBeacon !== 'function') return;
  try {
    const payload = JSON.stringify({
      scope,
      message: err.message,
      stack: err.stack?.split('\n').slice(0, 15).join('\n'),
      componentStack: componentStack?.split('\n').slice(0, 15).join('\n'),
      path: window.location.pathname,
      at: new Date().toISOString(),
    });
    navigator.sendBeacon(url, new Blob([payload], { type: 'application/json' }));
  } catch {
    /* reporting must never throw */
  }
}
