import { ReactNode } from 'react';
import { Link, Navigate, useLocation } from 'react-router-dom';
import { ShieldAlert } from 'lucide-react';
import { Role } from '../services/auth';
import { useAuthStore } from '../stores/authStore';

/** Redirects anonymous visitors to /login (remembering where they wanted to go). */
export default function ProtectedRoute({ children }: { children: ReactNode }) {
  const status = useAuthStore((s) => s.status);
  const location = useLocation();
  if (status === 'anonymous') return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return <>{children}</>;
}

/** Hides a page from users whose role is too low (the API enforces the same rule server-side). */
export function RequireRole({ minimum, children }: { minimum: Role; children: ReactNode }) {
  const allowed = useAuthStore((s) => s.can(minimum));
  if (allowed) return <>{children}</>;
  return (
    <div role="alert" className="mx-auto flex max-w-md flex-col items-center px-4 py-24 text-center">
      <ShieldAlert className="mb-4 text-amber-400" size={44} aria-hidden="true" />
      <h2 className="text-xl font-semibold text-slate-100">You do not have access to this page</h2>
      <p className="mt-2 text-sm text-slate-400">This area needs the “{minimum}” role. Ask an administrator if you need it.</p>
      <Link to="/" className="mt-6 rounded-xl border border-slate-700 bg-slate-800/60 px-4 py-2 text-sm text-slate-200 hover:bg-slate-700/60">
        Back to dashboard
      </Link>
    </div>
  );
}
