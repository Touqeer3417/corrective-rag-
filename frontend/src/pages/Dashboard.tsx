import { ReactNode, useCallback, useEffect, useState } from 'react';
import { Activity, AlertCircle, AlertTriangle, CheckCircle, Clock, FileText, TrendingUp } from 'lucide-react';
import ErrorBanner from '../components/ErrorBanner';
import StatusBadge from '../components/StatusBadge';
import { DOCUMENT_POLL_MS } from '../config';
import { usePolling } from '../hooks/usePolling';
import { useReducedMotion } from '../hooks/useReducedMotion';
import { errorMessage } from '../services/apiError';
import { getDocumentStats, getSystemStatus } from '../services/documents';
import { hasInProgressDocuments, useDocumentStore } from '../stores/documentStore';
import { DocumentStats, SystemStatus } from '../types/document';
import { formatDate } from '../utils/format';

type Tone = 'cyan' | 'emerald' | 'amber' | 'rose';

export default function Dashboard() {
  const documents = useDocumentStore((s) => s.documents);
  const fetchDocuments = useDocumentStore((s) => s.fetchDocuments);
  const documentsError = useDocumentStore((s) => s.error);
  const [stats, setStats] = useState<DocumentStats | null>(null);
  const [statsError, setStatsError] = useState<string | null>(null);
  const [system, setSystem] = useState<SystemStatus | null | 'unavailable'>(null);

  const loadStats = useCallback(async () => {
    try {
      setStats(await getDocumentStats());
      setStatsError(null);
    } catch (error) {
      setStatsError(errorMessage(error));
    }
  }, []);

  const loadSystem = useCallback(async () => {
    try {
      setSystem(await getSystemStatus());
    } catch {
      setSystem('unavailable');
    }
  }, []);

  const refresh = useCallback(() => {
    void fetchDocuments({ silent: true });
    void loadStats();
    void loadSystem();
  }, [fetchDocuments, loadStats, loadSystem]);

  useEffect(() => {
    void fetchDocuments();
    void loadStats();
    void loadSystem();
  }, [fetchDocuments, loadStats, loadSystem]);

  const inProgress = (stats ? (stats.by_status.pending ?? 0) + (stats.by_status.processing ?? 0) > 0 : false) || hasInProgressDocuments(documents);
  usePolling(refresh, DOCUMENT_POLL_MS, inProgress);
  usePolling(() => void loadSystem(), 30_000, true);

  const total = stats?.total ?? 0;
  const indexed = stats?.by_status.indexed ?? 0;
  const pending = stats?.by_status.pending ?? 0;
  const processing = stats?.by_status.processing ?? 0;
  const errors = stats?.by_status.error ?? 0;
  const workerMissing = typeof system === 'object' && system !== null && pending + processing > 0 && system.queue.workers === 0;

  return (
    <div className="mx-auto max-w-7xl space-y-8 px-4 py-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="bg-gradient-to-r from-cyan-400 via-violet-400 to-emerald-400 bg-clip-text text-3xl font-bold text-transparent">Dashboard</h1>
          <p className="mt-1 text-sm text-slate-400">Overview of your knowledge base</p>
        </div>
        <SystemBadge system={system} />
      </div>

      {statsError && <ErrorBanner message={`Could not load statistics. ${statsError}`} onRetry={refresh} />}
      {documentsError && !statsError && <ErrorBanner message={`Could not refresh the document list. ${documentsError}`} onRetry={refresh} />}
      {workerMissing && (
        <div role="alert" className="flex items-center gap-3 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-200">
          <AlertTriangle size={18} className="shrink-0 text-amber-400" aria-hidden="true" />
          No indexing worker is running, so queued documents will not be processed until one starts.
        </div>
      )}

      <section aria-label="Knowledge base statistics" className="grid grid-cols-1 gap-5 md:grid-cols-2 lg:grid-cols-4">
        <StatCard icon={<FileText size={22} />} label="Total Documents" value={total} tone="cyan" caption={stats ? `${stats.total_chunks} chunks indexed` : '—'} />
        <StatCard
          icon={<CheckCircle size={22} />}
          label="Indexed"
          value={indexed}
          tone="emerald"
          caption={total > 0 ? `${Math.round((indexed / total) * 100)}% of documents` : '—'}
        />
        <StatCard
          icon={<Clock size={22} />}
          label="Pending"
          value={pending + processing}
          tone="amber"
          caption={pending + processing > 0 ? `${processing} processing · ${pending} queued` : 'Nothing waiting'}
        />
        <StatCard icon={<AlertCircle size={22} />} label="Errors" value={errors} tone="rose" caption={errors === 0 ? 'All good' : 'Needs attention'} />
      </section>

      <section aria-labelledby="recent-heading" className="overflow-hidden rounded-2xl border border-slate-700/50 bg-slate-900/40 shadow-[0_0_40px_rgba(0,0,0,0.2)] backdrop-blur-xl">
        <div className="flex items-center justify-between border-b border-slate-700/40 px-6 py-5">
          <div className="flex items-center gap-3">
            <div className="rounded-lg border border-violet-500/20 bg-violet-500/10 p-2">
              <TrendingUp size={18} className="text-violet-400" aria-hidden="true" />
            </div>
            <h2 id="recent-heading" className="text-lg font-semibold text-slate-100">
              Recent Uploads
            </h2>
          </div>
          <span className="rounded-full border border-slate-700/40 bg-slate-800/50 px-2.5 py-1 text-xs text-slate-400">Last 5 documents</span>
        </div>

        {documents.length === 0 ? (
          <div className="px-6 py-16 text-center">
            <div className="relative mb-4 inline-block">
              <div aria-hidden="true" className="absolute inset-0 rounded-full bg-slate-500/10 blur-xl" />
              <FileText size={40} className="relative text-slate-500" aria-hidden="true" />
            </div>
            <p className="text-slate-300">No documents uploaded yet</p>
            <p className="mt-1 text-sm text-slate-400">Upload documents to build your knowledge base</p>
          </div>
        ) : (
          <ul className="divide-y divide-slate-700/30">
            {documents.slice(0, 5).map((doc) => (
              <li key={doc.document_id} className="group flex items-center justify-between px-6 py-4 transition-colors duration-300 hover:bg-slate-800/30">
                <div className="flex min-w-0 items-center gap-4">
                  <div className="rounded-xl border border-slate-700/40 bg-slate-800/50 p-2.5 transition-all duration-300 group-hover:border-cyan-500/30 group-hover:bg-cyan-500/5">
                    <FileText size={18} className="text-slate-400 transition-colors group-hover:text-cyan-400" aria-hidden="true" />
                  </div>
                  <div className="min-w-0">
                    <p className="truncate font-medium text-slate-200 transition-colors group-hover:text-cyan-300">{doc.original_name}</p>
                    <p className="mt-0.5 text-sm text-slate-400">
                      {(doc.file_type ?? '').toUpperCase()} · {doc.chunk_count ?? 0} chunks · {formatDate(doc.created_at)}
                    </p>
                  </div>
                </div>
                <StatusBadge status={doc.status} />
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function SystemBadge({ system }: { system: SystemStatus | null | 'unavailable' }) {
  if (system === null) {
    return <span className="rounded-full border border-slate-700 px-3 py-1.5 text-xs text-slate-400">Checking system…</span>;
  }
  if (system === 'unavailable') {
    return (
      <span role="status" className="flex items-center gap-2 rounded-full border border-rose-500/30 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-300">
        <AlertCircle size={14} aria-hidden="true" /> Status unavailable
      </span>
    );
  }
  if (system.ready) {
    return (
      <span role="status" className="flex items-center gap-2 rounded-full border border-emerald-500/20 bg-emerald-500/10 px-3 py-1.5 text-xs font-medium text-emerald-400">
        <Activity size={14} aria-hidden="true" /> System operational
      </span>
    );
  }
  const failing = Object.entries(system.checks)
    .filter(([, value]) => value !== 'ok')
    .map(([name]) => name.replace('_', ' '));
  return (
    <span role="status" className="flex items-center gap-2 rounded-full border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-300">
      <AlertTriangle size={14} aria-hidden="true" /> Degraded{failing.length ? `: ${failing.join(', ')}` : ''}
    </span>
  );
}

const TONES: Record<Tone, { bg: string; border: string; text: string; glow: string; gradient: string }> = {
  cyan: { bg: 'bg-cyan-500/10', border: 'border-cyan-500/20', text: 'text-cyan-400', glow: 'shadow-[0_0_20px_rgba(6,182,212,0.1)]', gradient: 'from-cyan-500/20 to-transparent' },
  emerald: { bg: 'bg-emerald-500/10', border: 'border-emerald-500/20', text: 'text-emerald-400', glow: 'shadow-[0_0_20px_rgba(16,185,129,0.1)]', gradient: 'from-emerald-500/20 to-transparent' },
  amber: { bg: 'bg-amber-500/10', border: 'border-amber-500/20', text: 'text-amber-400', glow: 'shadow-[0_0_20px_rgba(245,158,11,0.1)]', gradient: 'from-amber-500/20 to-transparent' },
  rose: { bg: 'bg-rose-500/10', border: 'border-rose-500/20', text: 'text-rose-400', glow: 'shadow-[0_0_20px_rgba(244,63,94,0.1)]', gradient: 'from-rose-500/20 to-transparent' },
};

function StatCard({ icon, label, value, tone, caption }: { icon: ReactNode; label: string; value: number; tone: Tone; caption: string }) {
  const reducedMotion = useReducedMotion();
  const [displayValue, setDisplayValue] = useState(value);

  useEffect(() => {
    if (reducedMotion || value === displayValue) {
      setDisplayValue(value);
      return undefined;
    }
    const start = displayValue;
    const steps = 20;
    let step = 0;
    const timer = setInterval(() => {
      step += 1;
      setDisplayValue(step >= steps ? value : Math.round(start + ((value - start) * step) / steps));
      if (step >= steps) clearInterval(timer);
    }, 30);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value, reducedMotion]);

  const c = TONES[tone];
  return (
    <div className={`group relative overflow-hidden rounded-2xl border bg-slate-900/40 p-5 backdrop-blur-xl transition-all duration-300 hover:scale-[1.02] ${c.border} ${c.glow}`}>
      <div aria-hidden="true" className={`absolute right-0 top-0 h-32 w-32 rounded-full bg-gradient-to-br opacity-50 blur-2xl transition-opacity group-hover:opacity-70 ${c.gradient}`} />
      <div className="relative flex items-start justify-between">
        <div className={`rounded-xl border p-3 ${c.bg} ${c.border}`}>
          <div className={c.text} aria-hidden="true">
            {icon}
          </div>
        </div>
        <span className={`rounded-full border px-2 py-1 text-xs font-medium ${c.bg} ${c.text} ${c.border}`}>{caption}</span>
      </div>
      <div className="relative mt-4">
        <p className="text-3xl font-bold text-slate-100" aria-label={`${label}: ${value}`}>
          {displayValue}
        </p>
        <p className="mt-1 text-sm text-slate-400">{label}</p>
      </div>
    </div>
  );
}
