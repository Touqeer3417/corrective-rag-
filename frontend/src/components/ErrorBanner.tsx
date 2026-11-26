import { AlertCircle, RotateCcw } from 'lucide-react';

interface Props {
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
}

/** Inline, announced error with an optional retry action. */
export default function ErrorBanner({ message, onRetry, retryLabel = 'Try again' }: Props) {
  return (
    <div
      role="alert"
      className="flex flex-wrap items-center gap-3 rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-sm text-rose-200"
    >
      <AlertCircle size={18} className="shrink-0 text-rose-400" aria-hidden="true" />
      <p className="min-w-0 flex-1 break-words">{message}</p>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="inline-flex items-center gap-1.5 rounded-lg border border-rose-400/40 px-3 py-1 text-xs font-medium text-rose-100 hover:bg-rose-500/20"
        >
          <RotateCcw size={12} aria-hidden="true" /> {retryLabel}
        </button>
      )}
    </div>
  );
}
