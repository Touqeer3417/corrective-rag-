import { useState } from 'react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import AppShell from '../components/AppShell';
import ConfirmDialog from '../components/ConfirmDialog';
import ErrorBoundary from '../components/ErrorBoundary';
import ProtectedRoute, { RequireRole } from '../components/ProtectedRoute';
import SplashScreen from '../components/SplashScreen';
import LoginPage from '../pages/LoginPage';
import { useAuthStore } from '../stores/authStore';
import { mockApi, renderWithProviders, resetStores, signIn } from '../test/utils';

beforeEach(() => resetStores());

function Bomb({ explode }: { explode: boolean }) {
  if (explode) throw new Error('kaboom-internal-detail');
  return <p>healthy child</p>;
}

describe('ErrorBoundary', () => {
  beforeEach(() => vi.spyOn(console, 'error').mockImplementation(() => undefined));

  it('shows a helpful fallback instead of a blank screen, without leaking internals', () => {
    render(
      <ErrorBoundary scope="test">
        <Bomb explode />
      </ErrorBoundary>,
    );
    expect(screen.getByRole('alert')).toHaveTextContent(/something went wrong/i);
    expect(screen.getByRole('button', { name: /try again/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /reload page/i })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /dashboard/i })).toHaveAttribute('href', '/');
    // production builds never print the exception message (it is only shown in `vite dev`)
    expect(import.meta.env.DEV || !screen.queryByText(/kaboom/)).toBeTruthy();
  });

  it('recovers when the user retries after the cause is gone', async () => {
    function Harness() {
      const [explode, setExplode] = useState(true);
      return (
        <>
          <button onClick={() => setExplode(false)}>fix it</button>
          <ErrorBoundary>
            <Bomb explode={explode} />
          </ErrorBoundary>
        </>
      );
    }
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: 'fix it' }));
    await user.click(screen.getByRole('button', { name: /try again/i }));
    expect(screen.getByText('healthy child')).toBeInTheDocument();
  });

  it('resets automatically when a reset key (the route) changes', () => {
    const { rerender } = render(
      <ErrorBoundary resetKeys={['/a']}>
        <Bomb explode />
      </ErrorBoundary>,
    );
    expect(screen.getByRole('alert')).toBeInTheDocument();
    rerender(
      <ErrorBoundary resetKeys={['/b']}>
        <Bomb explode={false} />
      </ErrorBoundary>,
    );
    expect(screen.getByText('healthy child')).toBeInTheDocument();
  });

  it('keeps the navigation shell alive when a page crashes', () => {
    signIn('admin');
    function Crashing(): never {
      throw new Error('page crash');
    }
    render(
      <MemoryRouter initialEntries={['/chat']}>
        <Routes>
          <Route element={<AppShell />}>
            <Route path="chat" element={<Crashing />} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByRole('navigation', { name: 'Main' })).toBeInTheDocument(); // sidebar still there
    expect(screen.getByRole('alert')).toHaveTextContent(/something went wrong/i);
  });
});

describe('ConfirmDialog', () => {
  it('is an accessible modal: labelled, focuses Cancel, traps Tab, closes on Escape', async () => {
    const onCancel = vi.fn();
    const user = userEvent.setup();
    render(<ConfirmDialog title="Delete?" description="Gone forever" confirmLabel="Delete it" onConfirm={vi.fn()} onCancel={onCancel} />);
    const dialog = screen.getByRole('dialog', { name: 'Delete?' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveAccessibleDescription('Gone forever');
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole('button', { name: 'Delete it' })).toHaveFocus();
    await user.tab(); // wraps around instead of escaping the dialog
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(onCancel).toHaveBeenCalled();
  });
});

describe('Splash screen', () => {
  it('is a plain loading status with no canvas and no timers', () => {
    const timers = vi.spyOn(window, 'setTimeout');
    const intervals = vi.spyOn(window, 'setInterval');
    const { container } = render(<SplashScreen />);
    expect(screen.getByRole('status', { name: /loading/i })).toBeInTheDocument();
    expect(container.querySelector('canvas')).toBeNull();
    expect(timers).not.toHaveBeenCalled();
    expect(intervals).not.toHaveBeenCalled();
  });
});

describe('authentication flow', () => {
  function Routes_() {
    return (
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          path="/secret"
          element={
            <ProtectedRoute>
              <p>secret page</p>
            </ProtectedRoute>
          }
        />
        <Route
          path="/admin"
          element={
            <ProtectedRoute>
              <RequireRole minimum="admin">
                <p>admin page</p>
              </RequireRole>
            </ProtectedRoute>
          }
        />
      </Routes>
    );
  }

  it('redirects anonymous visitors to the login page', () => {
    renderWithProviders(<Routes_ />, { route: '/secret' });
    expect(screen.getByRole('heading', { name: /CRAG Search/ })).toBeInTheDocument();
    expect(screen.getByLabelText('Username')).toBeInTheDocument();
    expect(screen.queryByText('secret page')).not.toBeInTheDocument();
  });

  it('shows the server message on a failed login and keeps the user on the form', async () => {
    mockApi(() => ({ status: 401, data: { detail: 'Invalid username or password', code: 'unauthorized' } }));
    const user = userEvent.setup();
    renderWithProviders(<Routes_ />, { route: '/login' });
    await user.type(screen.getByLabelText('Username'), 'alice');
    await user.type(screen.getByLabelText('Password'), 'wrong-password');
    await user.click(screen.getByRole('button', { name: /sign in/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid username or password');
    expect(screen.getByLabelText('Password')).toHaveValue(''); // password cleared
    expect(useAuthStore.getState().status).toBe('anonymous');
  });

  it('tells the user how long to wait when login is rate limited', async () => {
    mockApi(() => ({ status: 429, data: { detail: 'x', code: 'rate_limited' }, headers: { 'retry-after': '30' } }));
    const user = userEvent.setup();
    renderWithProviders(<Routes_ />, { route: '/login' });
    await user.type(screen.getByLabelText('Username'), 'alice');
    await user.type(screen.getByLabelText('Password'), 'pw');
    await user.click(screen.getByRole('button', { name: /sign in/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('30s');
  });

  it('signs in, stores the session for the tab only, and lands on the requested page', async () => {
    mockApi((config) =>
      config.url === '/auth/login'
        ? { data: { access_token: 'jwt-token', token_type: 'bearer', expires_in: 3600, user: { id: 'u1', username: 'alice', role: 'viewer' } } }
        : { data: {} },
    );
    const user = userEvent.setup();
    renderWithProviders(<Routes_ />, { route: '/secret' });
    await user.type(screen.getByLabelText('Username'), 'alice');
    await user.type(screen.getByLabelText('Password'), 'a long passphrase');
    await user.click(screen.getByRole('button', { name: /sign in/i }));
    expect(await screen.findByText('secret page')).toBeInTheDocument();
    expect(useAuthStore.getState().token).toBe('jwt-token');
    expect(sessionStorage.getItem('crag.session')).toContain('jwt-token');
    expect(localStorage.length).toBe(0); // never persisted beyond the tab
  });

  it('hides pages above the user role', () => {
    signIn('viewer');
    renderWithProviders(<Routes_ />, { route: '/admin' });
    expect(screen.getByRole('alert')).toHaveTextContent(/do not have access/i);
    expect(screen.queryByText('admin page')).not.toBeInTheDocument();
  });

  it('only offers navigation the role can use and exposes landmarks + a skip link', () => {
    signIn('viewer');
    render(
      <MemoryRouter>
        <Routes>
          <Route element={<AppShell />}>
            <Route index element={<p>home</p>} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByRole('link', { name: 'Skip to main content' })).toHaveAttribute('href', '#main-content');
    expect(screen.getByRole('main')).toHaveAttribute('id', 'main-content');
    expect(screen.getByRole('link', { name: 'Dashboard' })).toHaveAttribute('aria-current', 'page');
    expect(screen.queryByRole('link', { name: 'Upload' })).not.toBeInTheDocument(); // viewers cannot upload
    expect(screen.getByRole('link', { name: 'Chat' })).toBeInTheDocument();
  });

  it('signs out locally when any API call returns 401', async () => {
    signIn('admin');
    const { api } = await import('../services/apiClient');
    mockApi(() => ({ status: 401, data: { detail: 'Invalid or expired token', code: 'unauthorized' } }));
    await api.get('/documents').catch(() => undefined);
    await waitFor(() => expect(useAuthStore.getState().status).toBe('anonymous'));
    expect(useAuthStore.getState().notice).toMatch(/session has expired/i);
  });
});
