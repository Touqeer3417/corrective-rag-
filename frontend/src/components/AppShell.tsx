import { Suspense } from 'react';
import { Link, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { Brain, ChevronRight, FileText, LayoutDashboard, Loader2, LogOut, MessageSquare, Upload } from 'lucide-react';
import { Role } from '../services/auth';
import { useAuthStore } from '../stores/authStore';
import ErrorBoundary from './ErrorBoundary';

const NAV_ITEMS: { path: string; label: string; icon: typeof FileText; minimum: Role }[] = [
  { path: '/', label: 'Dashboard', icon: LayoutDashboard, minimum: 'viewer' },
  { path: '/upload', label: 'Upload', icon: Upload, minimum: 'editor' },
  { path: '/documents', label: 'Documents', icon: FileText, minimum: 'viewer' },
  { path: '/chat', label: 'Chat', icon: MessageSquare, minimum: 'viewer' },
];

function PageLoading() {
  return (
    <div role="status" className="flex items-center justify-center gap-2 py-24 text-sm text-slate-400">
      <Loader2 className="animate-spin" size={18} aria-hidden="true" /> Loading…
    </div>
  );
}

export default function AppShell() {
  const location = useLocation();
  const navigate = useNavigate();
  const user = useAuthStore((s) => s.user);
  const can = useAuthStore((s) => s.can);
  const logout = useAuthStore((s) => s.logout);
  const items = NAV_ITEMS.filter((item) => can(item.minimum));

  const signOut = async () => {
    await logout();
    navigate('/login', { replace: true });
  };

  return (
    <div className="flex min-h-screen flex-col bg-slate-950 text-slate-100 md:flex-row">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[70] focus:rounded-lg focus:bg-cyan-500 focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:text-slate-950"
      >
        Skip to main content
      </a>

      {/* Sidebar (top bar on small screens) */}
      <aside className="flex flex-col border-b border-slate-800/60 bg-slate-900/80 backdrop-blur-xl md:min-h-screen md:w-64 md:border-b-0 md:border-r">
        <div className="border-b border-slate-800/60 p-4 md:p-6">
          <div className="flex items-center gap-3">
            <div className="relative">
              <div className="absolute inset-0 rounded-full bg-cyan-500/20 blur-lg" aria-hidden="true" />
              <Brain className="relative h-8 w-8 text-cyan-400" aria-hidden="true" />
            </div>
            <div>
              <p className="bg-gradient-to-r from-cyan-400 to-violet-400 bg-clip-text text-lg font-bold text-transparent">CRAG Search</p>
              <p className="text-[10px] uppercase tracking-widest text-slate-400">Knowledge Base</p>
            </div>
          </div>
        </div>

        <nav aria-label="Main" className="flex gap-1 overflow-x-auto p-2 md:flex-1 md:flex-col md:space-y-1 md:overflow-visible md:p-4">
          {items.map((item) => {
            const isActive = item.path === '/' ? location.pathname === '/' : location.pathname.startsWith(item.path);
            return (
              <Link
                key={item.path}
                to={item.path}
                aria-current={isActive ? 'page' : undefined}
                className={`group flex shrink-0 items-center gap-3 rounded-xl border px-4 py-3 text-sm font-medium transition-all duration-300 ${
                  isActive
                    ? 'border-cyan-500/20 bg-cyan-500/10 text-cyan-400 shadow-[0_0_15px_rgba(6,182,212,0.1)]'
                    : 'border-transparent text-slate-400 hover:bg-slate-800/50 hover:text-slate-200'
                }`}
              >
                <item.icon size={18} className="transition-transform group-hover:scale-110" aria-hidden="true" />
                <span>{item.label}</span>
                {isActive && <ChevronRight size={14} className="ml-auto hidden text-cyan-400/60 md:block" aria-hidden="true" />}
              </Link>
            );
          })}
        </nav>

        {user && (
          <div className="flex items-center gap-3 border-t border-slate-800/60 p-3 md:p-4">
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium text-slate-200">{user.username}</p>
              <p className="text-xs capitalize text-slate-400">{user.role}</p>
            </div>
            {user.id !== 'anonymous' && (
              <button
                type="button"
                onClick={signOut}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 px-3 py-1.5 text-xs font-medium text-slate-300 hover:bg-slate-800"
              >
                <LogOut size={14} aria-hidden="true" /> Sign out
              </button>
            )}
          </div>
        )}
      </aside>

      <main id="main-content" tabIndex={-1} className="min-w-0 flex-1 overflow-auto focus:outline-none">
        {/* One crash must not blank the whole app: the shell stays, the page recovers. */}
        <ErrorBoundary scope={`route:${location.pathname}`} resetKeys={[location.pathname]}>
          <Suspense fallback={<PageLoading />}>
            <Outlet />
          </Suspense>
        </ErrorBoundary>
      </main>
    </div>
  );
}
