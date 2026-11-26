import { useEffect, useState } from 'react';
import { ArrowUpDown, FileText, Filter, Loader2, RotateCcw, Search, Trash2 } from 'lucide-react';
import ConfirmDialog from '../components/ConfirmDialog';
import ErrorBanner from '../components/ErrorBanner';
import StatusBadge from '../components/StatusBadge';
import { useToast } from '../components/ToastProvider';
import { DOCUMENT_POLL_MS } from '../config';
import { usePolling } from '../hooks/usePolling';
import { errorMessage } from '../services/apiError';
import { deleteDocument, reindexDocument } from '../services/documents';
import { useAuthStore } from '../stores/authStore';
import { hasInProgressDocuments, useDocumentStore } from '../stores/documentStore';
import { DocumentInfo } from '../types/document';
import { formatDate } from '../utils/format';

const FILTERS = ['all', 'indexed', 'processing', 'pending', 'error'];

export default function DocumentLibrary() {
  const { documents, total, loading, loaded, error, fetchDocuments, removeDocument } = useDocumentStore();
  const toast = useToast();
  const canDelete = useAuthStore((s) => s.can('admin'));
  const canReindex = useAuthStore((s) => s.can('editor'));

  const [searchQuery, setSearchQuery] = useState('');
  const [sortBy, setSortBy] = useState<'name' | 'date' | 'chunks'>('date');
  const [filterStatus, setFilterStatus] = useState<string>('all');
  const [pendingDelete, setPendingDelete] = useState<DocumentInfo | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [retrying, setRetrying] = useState<string | null>(null);

  useEffect(() => {
    void fetchDocuments();
  }, [fetchDocuments]);

  // Keep the table live while anything is still being indexed (paused while the tab is hidden).
  usePolling(() => void fetchDocuments({ silent: true }), DOCUMENT_POLL_MS, hasInProgressDocuments(documents));

  const confirmDelete = async () => {
    if (!pendingDelete) return;
    setDeleting(true);
    try {
      await deleteDocument(pendingDelete.document_id);
      removeDocument(pendingDelete.document_id);
      toast.success(`Deleted “${pendingDelete.original_name}”.`);
      setPendingDelete(null);
    } catch (err) {
      toast.error(`Could not delete “${pendingDelete.original_name}”. ${errorMessage(err)}`);
      void fetchDocuments({ silent: true }); // the server may have partially progressed (status "deleting")
    } finally {
      setDeleting(false);
    }
  };

  const retryIndexing = async (doc: DocumentInfo) => {
    setRetrying(doc.document_id);
    try {
      await reindexDocument(doc.document_id);
      toast.info(`Re-indexing “${doc.original_name}”.`);
      void fetchDocuments({ silent: true });
    } catch (err) {
      toast.error(`Could not restart indexing. ${errorMessage(err)}`);
    } finally {
      setRetrying(null);
    }
  };

  const filteredDocs = documents
    .filter((d) => {
      const matchesSearch = d.original_name.toLowerCase().includes(searchQuery.toLowerCase());
      const matchesFilter = filterStatus === 'all' || d.status === filterStatus;
      return matchesSearch && matchesFilter;
    })
    .sort((a, b) => {
      if (sortBy === 'name') return a.original_name.localeCompare(b.original_name);
      if (sortBy === 'chunks') return b.chunk_count - a.chunk_count;
      return new Date(b.created_at || 0).getTime() - new Date(a.created_at || 0).getTime();
    });

  const columnHeader = 'px-6 py-4 text-xs font-semibold uppercase tracking-wider text-slate-400';

  return (
    <div className="mx-auto max-w-7xl space-y-6 px-4 py-6">
      <div className="flex flex-col justify-between gap-4 md:flex-row md:items-center">
        <div>
          <h1 className="bg-gradient-to-r from-cyan-400 via-violet-400 to-emerald-400 bg-clip-text text-3xl font-bold text-transparent">Document Library</h1>
          <p className="mt-1 text-sm text-slate-400">{total} documents in your knowledge base</p>
        </div>
        <div className="relative">
          <label htmlFor="document-search" className="sr-only">
            Search documents by name
          </label>
          <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" aria-hidden="true" />
          <input
            id="document-search"
            type="search"
            placeholder="Search documents..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="w-64 rounded-xl border border-slate-700/50 bg-slate-900/60 py-2.5 pl-9 pr-4 text-sm text-slate-200 placeholder-slate-400 transition-all focus:border-cyan-500/40"
          />
        </div>
      </div>

      {error && <ErrorBanner message={error} onRetry={() => void fetchDocuments()} />}

      <div role="group" aria-label="Filter and sort" className="flex flex-wrap items-center gap-3">
        {FILTERS.map((status) => (
          <button
            key={status}
            type="button"
            aria-pressed={filterStatus === status}
            onClick={() => setFilterStatus(status)}
            className={`rounded-full border px-3.5 py-1.5 text-xs font-medium capitalize transition-all duration-300 ${
              filterStatus === status
                ? 'border-cyan-500/30 bg-cyan-500/15 text-cyan-400 shadow-[0_0_12px_rgba(6,182,212,0.15)]'
                : 'border-slate-700/40 bg-slate-900/40 text-slate-400 hover:border-slate-600 hover:text-slate-300'
            }`}
          >
            {status}
          </button>
        ))}
        <div className="mx-1 h-6 w-px bg-slate-700/50" aria-hidden="true" />
        <button
          type="button"
          onClick={() => setSortBy(sortBy === 'date' ? 'name' : sortBy === 'name' ? 'chunks' : 'date')}
          className="flex items-center gap-1.5 rounded-full border border-slate-700/40 px-3 py-1.5 text-xs font-medium text-slate-400 transition-all hover:border-slate-600 hover:text-slate-300"
        >
          <ArrowUpDown size={12} aria-hidden="true" />
          Sort by {sortBy}
        </button>
      </div>

      <div className="overflow-hidden rounded-2xl border border-slate-700/50 bg-slate-900/40 shadow-[0_0_40px_rgba(0,0,0,0.2)] backdrop-blur-xl">
        {loading && !loaded && (
          <p role="status" className="flex items-center justify-center gap-2 px-6 py-10 text-sm text-slate-400">
            <Loader2 className="animate-spin" size={16} aria-hidden="true" /> Loading documents…
          </p>
        )}
        <div className="overflow-x-auto">
          <table className="w-full text-left">
            <caption className="sr-only">Uploaded documents with type, chunk count, status and actions</caption>
            <thead>
              <tr className="border-b border-slate-700/40 bg-slate-800/30">
                <th scope="col" className={columnHeader}>Document</th>
                <th scope="col" className={columnHeader}>Type</th>
                <th scope="col" className={columnHeader}>Chunks</th>
                <th scope="col" className={columnHeader}>Status</th>
                <th scope="col" className={`${columnHeader} text-right`}>Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-700/30">
              {filteredDocs.map((doc) => (
                <tr key={doc.document_id} className="group transition-all duration-300 hover:bg-slate-800/30">
                  <td className="px-6 py-4">
                    <div className="flex items-center gap-4">
                      <div className="rounded-xl border border-slate-700/40 bg-slate-800/50 p-2.5 transition-all duration-300 group-hover:border-cyan-500/30 group-hover:bg-cyan-500/5">
                        <FileText size={18} className="text-slate-400 transition-colors group-hover:text-cyan-400" aria-hidden="true" />
                      </div>
                      <div className="min-w-0">
                        <p className="truncate text-sm font-medium text-slate-200 transition-colors group-hover:text-cyan-300">{doc.original_name}</p>
                        <p className="mt-0.5 text-xs text-slate-400">{formatDate(doc.created_at)}</p>
                      </div>
                    </div>
                  </td>
                  <td className="px-6 py-4">
                    <span className="inline-flex items-center rounded-md border border-slate-700/40 bg-slate-800/50 px-2.5 py-1 text-xs font-medium uppercase text-slate-300">{doc.file_type}</span>
                  </td>
                  <td className="px-6 py-4">
                    <div className="flex items-center gap-2">
                      <div className="h-1.5 w-16 overflow-hidden rounded-full bg-slate-700/50" aria-hidden="true">
                        <div className="h-full rounded-full bg-gradient-to-r from-cyan-500 to-violet-500" style={{ width: `${Math.min((doc.chunk_count / 50) * 100, 100)}%` }} />
                      </div>
                      <span className="text-sm text-slate-300">{doc.chunk_count}</span>
                    </div>
                  </td>
                  <td className="px-6 py-4">
                    <StatusBadge status={doc.status} />
                    {doc.status === 'error' && doc.error_message && (
                      <p className="mt-1 max-w-xs text-xs text-rose-300" title={doc.error_message}>
                        {doc.error_message}
                      </p>
                    )}
                  </td>
                  <td className="px-6 py-4 text-right">
                    <div className="inline-flex items-center gap-1">
                      {canReindex && doc.status === 'error' && (
                        <button
                          type="button"
                          onClick={() => void retryIndexing(doc)}
                          disabled={retrying === doc.document_id}
                          aria-label={`Retry indexing ${doc.original_name}`}
                          className="rounded-lg border border-transparent p-2 text-slate-400 transition-all duration-300 hover:border-cyan-500/20 hover:bg-cyan-500/10 hover:text-cyan-400 disabled:opacity-50"
                        >
                          {retrying === doc.document_id ? <Loader2 size={16} className="animate-spin" aria-hidden="true" /> : <RotateCcw size={16} aria-hidden="true" />}
                        </button>
                      )}
                      {canDelete && (
                        <button
                          type="button"
                          onClick={() => setPendingDelete(doc)}
                          aria-label={`Delete ${doc.original_name}`}
                          className="rounded-lg border border-transparent p-2 text-slate-400 transition-all duration-300 hover:border-rose-500/20 hover:bg-rose-500/10 hover:text-rose-400"
                        >
                          <Trash2 size={16} aria-hidden="true" />
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
              {filteredDocs.length === 0 && loaded && (
                <tr>
                  <td colSpan={5} className="px-6 py-16 text-center">
                    <div className="relative mb-4 inline-block">
                      <div aria-hidden="true" className="absolute inset-0 rounded-full bg-slate-500/10 blur-xl" />
                      <Filter size={40} className="relative text-slate-500" aria-hidden="true" />
                    </div>
                    <p className="text-slate-300">No documents found</p>
                    <p className="mt-1 text-sm text-slate-400">Try adjusting your search or filters</p>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {pendingDelete && (
        <ConfirmDialog
          title="Delete this document?"
          description={`“${pendingDelete.original_name}” and everything indexed from it will be permanently removed from search. This cannot be undone.`}
          confirmLabel="Delete document"
          busy={deleting}
          onConfirm={() => void confirmDelete()}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  );
}
