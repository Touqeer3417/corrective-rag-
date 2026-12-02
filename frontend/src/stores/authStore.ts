import { create } from 'zustand';
import { configureApiClient } from '../services/apiClient';
import { ApiError, toApiError } from '../services/apiError';
import { loginRequest, logoutRequest, meRequest, refreshRequest, Role, TokenResponse, User, hasRole } from '../services/auth';

const STORAGE_KEY = 'crag.session';

interface StoredSession {
  token: string;
  expiresAt: number;
}

/**
 * Session handling.
 *  - The bearer token is held in memory and mirrored to sessionStorage (per tab, cleared when the
 *    tab closes) so a page refresh does not sign the user out. No cookies => no CSRF surface.
 *  - It is refreshed shortly before it expires; the server caps the total session length.
 *  - A 401 from any API call signs the user out (see configureApiClient below).
 *  - When the backend runs with AUTH_ENABLED=false (development only) GET /auth/me succeeds
 *    without a token and the app works without a login screen.
 */
interface AuthState {
  status: 'unknown' | 'authenticated' | 'anonymous';
  user: User | null;
  token: string | null;
  expiresAt: number | null;
  /** Why the user was signed out (shown on the login page). */
  notice: string | null;
  restore: () => Promise<void>;
  login: (username: string, password: string) => Promise<void>;
  logout: (options?: { notice?: string; callServer?: boolean }) => Promise<void>;
  can: (minimum: Role) => boolean;
}

let refreshTimer: ReturnType<typeof setTimeout> | undefined;

/**
 * Hosts that park an idle API (e.g. Render) can take a minute or more to answer the first request:
 * it times out or gets a 502/503 while the server wakes up. Session restore retries those transient
 * failures (keeping the splash up) instead of treating them as "signed out" and showing the login form.
 * With the request timeout of 30 s this waits roughly two minutes in the worst case.
 */
export const RESTORE_ATTEMPTS = 4;
export const RESTORE_RETRY_DELAY_MS = 2_000;

function isTransient(error: ApiError): boolean {
  return error.kind === 'network' || error.kind === 'timeout' || (error.status !== null && error.status >= 500);
}

function readStored(): StoredSession | null {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as StoredSession;
    return parsed.token && parsed.expiresAt > Date.now() ? parsed : null;
  } catch {
    return null;
  }
}

function writeStored(session: StoredSession | null): void {
  try {
    if (session) sessionStorage.setItem(STORAGE_KEY, JSON.stringify(session));
    else sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    /* storage unavailable (private mode): the in-memory session still works for this page view */
  }
}

export const useAuthStore = create<AuthState>((set, get) => {
  const apply = (response: TokenResponse) => {
    const expiresAt = Date.now() + response.expires_in * 1000;
    writeStored({ token: response.access_token, expiresAt });
    set({ status: 'authenticated', user: response.user, token: response.access_token, expiresAt, notice: null });
    scheduleRefresh(response.expires_in * 1000);
  };

  const scheduleRefresh = (lifetimeMs: number) => {
    if (refreshTimer) clearTimeout(refreshTimer);
    // refresh at ~75% of the lifetime (never sooner than 30s)
    refreshTimer = setTimeout(async () => {
      try {
        apply(await refreshRequest());
      } catch (error) {
        const apiError = toApiError(error);
        // A real auth failure is handled by the 401 interceptor; transient errors just retry later.
        if (!apiError.isUnauthorized) scheduleRefresh(60_000);
      }
    }, Math.max(lifetimeMs * 0.75, 30_000));
  };

  return {
    status: 'unknown',
    user: null,
    token: null,
    expiresAt: null,
    notice: null,

    restore: async () => {
      const stored = readStored();
      if (stored) set({ token: stored.token, expiresAt: stored.expiresAt });
      for (let attempt = 1; ; attempt += 1) {
        try {
          const user = await meRequest();
          set({ status: 'authenticated', user, token: stored?.token ?? null, expiresAt: stored?.expiresAt ?? null });
          if (stored) scheduleRefresh(stored.expiresAt - Date.now());
          return;
        } catch (error) {
          if (attempt < RESTORE_ATTEMPTS && isTransient(toApiError(error))) {
            await new Promise((resolve) => setTimeout(resolve, RESTORE_RETRY_DELAY_MS));
            continue;
          }
          writeStored(null);
          set({ status: 'anonymous', user: null, token: null, expiresAt: null });
          return;
        }
      }
    },

    login: async (username, password) => {
      const response = await loginRequest(username, password); // throws ApiError (shown by the form)
      apply(response);
    },

    logout: async ({ notice, callServer = true } = {}) => {
      if (refreshTimer) clearTimeout(refreshTimer);
      if (callServer && get().token) {
        try {
          await logoutRequest(); // revoke the token server-side; ignore failures
        } catch {
          /* already expired or server unreachable: signing out locally is what matters */
        }
      }
      writeStored(null);
      set({ status: 'anonymous', user: null, token: null, expiresAt: null, notice: notice ?? null });
    },

    can: (minimum) => hasRole(get().user, minimum),
  };
});

configureApiClient({
  getToken: () => useAuthStore.getState().token,
  onUnauthorized: () => {
    if (useAuthStore.getState().status === 'authenticated') {
      void useAuthStore.getState().logout({ notice: 'Your session has expired. Please sign in again.', callServer: false });
    }
  },
});

export type { ApiError };
