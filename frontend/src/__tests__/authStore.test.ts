import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RESTORE_ATTEMPTS, RESTORE_RETRY_DELAY_MS, useAuthStore } from '../stores/authStore';
import { mockApi, MockResponse, resetStores } from '../test/utils';

const anonymousAdmin = { id: 'anonymous', username: 'anonymous', role: 'admin' };

async function restoreWithTimers(): Promise<void> {
  const pending = useAuthStore.getState().restore();
  await vi.advanceTimersByTimeAsync(RESTORE_ATTEMPTS * RESTORE_RETRY_DELAY_MS);
  await pending;
}

describe('session restore', () => {
  beforeEach(() => {
    resetStores();
    useAuthStore.setState({ status: 'unknown' });
    vi.useFakeTimers();
  });
  afterEach(() => vi.useRealTimers());

  it('waits for a sleeping API instead of showing the login form (login-free deployment)', async () => {
    const answers: MockResponse[] = ['timeout', { status: 502 }, { data: anonymousAdmin }];
    const { calls } = mockApi(() => answers.shift() ?? 'network');

    await restoreWithTimers();

    expect(calls).toHaveLength(3);
    expect(useAuthStore.getState().status).toBe('authenticated');
    expect(useAuthStore.getState().user?.id).toBe('anonymous');
  });

  it('goes to the login form at once when the server requires sign-in', async () => {
    const { calls } = mockApi(() => ({ status: 401, data: { detail: 'Authentication required' } }));

    await restoreWithTimers();

    expect(calls).toHaveLength(1);
    expect(useAuthStore.getState().status).toBe('anonymous');
  });

  it('gives up after a bounded number of attempts when the API stays unreachable', async () => {
    const { calls } = mockApi(() => 'network');

    await restoreWithTimers();

    expect(calls).toHaveLength(RESTORE_ATTEMPTS);
    expect(useAuthStore.getState().status).toBe('anonymous');
  });
});
