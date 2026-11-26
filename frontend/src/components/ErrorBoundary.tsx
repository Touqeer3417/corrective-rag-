import { Component, ErrorInfo, ReactNode } from 'react';
import { AlertTriangle, Home, RefreshCw, RotateCcw } from 'lucide-react';
import { reportClientError } from '../utils/reportError';

interface FallbackProps {
  error: Error;
  reset: () => void;
}

interface Props {
  children: ReactNode;
  /** Label used in logs, e.g. "route:/chat". */
  scope?: string;
  /** When any of these values change the boundary recovers (e.g. the current route). */
  resetKeys?: unknown[];
  fallback?: (props: FallbackProps) => ReactNode;
  /** `compact` renders a smaller card for use inside a page. */
  variant?: 'page' | 'compact';
}

interface State {
  error: Error | null;
}

function keysChanged(a: unknown[] = [], b: unknown[] = []): boolean {
  return a.length !== b.length || a.some((value, index) => !Object.is(value, b[index]));
}

export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    reportClientError(error, info.componentStack, this.props.scope);
  }

  componentDidUpdate(previous: Props): void {
    if (this.state.error && keysChanged(previous.resetKeys, this.props.resetKeys)) this.reset();
  }

  reset = (): void => this.setState({ error: null });

  render(): ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;
    if (this.props.fallback) return this.props.fallback({ error, reset: this.reset });
    return <ErrorFallback error={error} reset={this.reset} variant={this.props.variant ?? 'page'} />;
  }
}

export function ErrorFallback({ error, reset, variant = 'page' }: FallbackProps & { variant?: 'page' | 'compact' }) {
  return (
    <div
      role="alert"
      className={`mx-auto flex max-w-xl flex-col items-center text-center ${variant === 'page' ? 'px-4 py-24' : 'px-4 py-10'}`}
    >
      <div className="relative mb-5">
        <div className="absolute inset-0 rounded-full bg-rose-500/20 blur-xl" aria-hidden="true" />
        <AlertTriangle className="relative text-rose-400" size={variant === 'page' ? 48 : 36} aria-hidden="true" />
      </div>
      <h2 className="text-xl font-semibold text-slate-100">Something went wrong</h2>
      <p className="mt-2 text-sm text-slate-400">
        This part of the app ran into an unexpected problem. Your documents and account are not affected.
        You can try again, or reload the page if the problem continues.
      </p>
      <div className="mt-6 flex flex-wrap justify-center gap-3">
        <button
          type="button"
          onClick={reset}
          className="inline-flex items-center gap-2 rounded-xl bg-gradient-to-r from-cyan-700 to-violet-600 px-4 py-2 text-sm font-medium text-white"
        >
          <RotateCcw size={16} aria-hidden="true" /> Try again
        </button>
        <button
          type="button"
          onClick={() => window.location.reload()}
          className="inline-flex items-center gap-2 rounded-xl border border-slate-700 bg-slate-800/60 px-4 py-2 text-sm font-medium text-slate-200 hover:bg-slate-700/60"
        >
          <RefreshCw size={16} aria-hidden="true" /> Reload page
        </button>
        <a
          href="/"
          className="inline-flex items-center gap-2 rounded-xl border border-slate-700 bg-slate-800/60 px-4 py-2 text-sm font-medium text-slate-200 hover:bg-slate-700/60"
        >
          <Home size={16} aria-hidden="true" /> Dashboard
        </a>
      </div>
      {import.meta.env.DEV && (
        <details className="mt-6 w-full rounded-lg border border-slate-700/60 bg-slate-900/60 p-3 text-left text-xs text-slate-400">
          <summary className="cursor-pointer text-slate-300">Technical details (development only)</summary>
          <pre className="mt-2 whitespace-pre-wrap break-words">{error.message}</pre>
        </details>
      )}
    </div>
  );
}
