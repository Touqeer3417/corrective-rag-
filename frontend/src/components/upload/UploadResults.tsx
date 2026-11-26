import { CheckCircle, Loader2, XCircle } from 'lucide-react';
import { getResultLabel, getResultStyles, UploadResult } from './uploadUtils';

function ResultIcon({ status }: { status: UploadResult['status'] }) {
  if (status === 'success') return <CheckCircle size={20} className="text-emerald-400" aria-hidden="true" />;
  if (status === 'error') return <XCircle size={20} className="text-rose-400" aria-hidden="true" />;
  return <Loader2 size={20} className="animate-spin text-amber-400" aria-hidden="true" />;
}

/** Per-file outcome. The list is a polite live region so status changes are announced. */
export default function UploadResults({ results }: { results: UploadResult[] }) {
  if (results.length === 0) return null;

  return (
    <section aria-labelledby="upload-results-heading" className="animate-in space-y-3">
      <h3 id="upload-results-heading" className="text-sm font-semibold uppercase tracking-wider text-slate-400">
        Upload Results
      </h3>
      <ul aria-live="polite" className="space-y-3">
        {results.map((result) => {
          const styles = getResultStyles(result.status);
          return (
            <li key={result.id} className={`flex items-center gap-4 rounded-xl border p-4 transition-all duration-300 ${styles.container}`}>
              <div className={`rounded-lg p-2 ${styles.iconBackground}`}>
                <ResultIcon status={result.status} />
              </div>
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-medium text-slate-200">{result.name}</p>
                <p className={`mt-0.5 break-words text-xs ${styles.text}`}>{result.message}</p>
              </div>
              <span className={`shrink-0 rounded-full px-2.5 py-1 text-xs font-medium ${styles.badge}`}>{getResultLabel(result.status)}</span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
