import { create } from 'zustand';
import { errorMessage } from '../services/apiError';
import { listDocuments } from '../services/documents';
import { DocumentInfo, IN_PROGRESS_STATUSES } from '../types/document';

interface DocumentStore {
  documents: DocumentInfo[];
  total: number;
  loading: boolean;
  /** User-presentable reason the last refresh failed (null when fine). */
  error: string | null;
  loaded: boolean;
  fetchDocuments: (options?: { silent?: boolean }) => Promise<void>;
  removeDocument: (id: string) => void;
  addDocument: (doc: DocumentInfo) => void;
}

export const useDocumentStore = create<DocumentStore>((set, get) => ({
  documents: [],
  total: 0,
  loading: false,
  error: null,
  loaded: false,

  /** `silent` (used by polling) keeps the table visible instead of flashing a spinner. */
  fetchDocuments: async ({ silent = false } = {}) => {
    if (!silent) set({ loading: true });
    try {
      const data = await listDocuments();
      set({ documents: data.documents ?? [], total: data.total ?? 0, loading: false, error: null, loaded: true });
    } catch (error) {
      // Keep whatever is already on screen; just tell the user why it could not be refreshed.
      set({ loading: false, error: errorMessage(error) });
    }
  },

  removeDocument: (id) => {
    set({ documents: get().documents.filter((d) => d.document_id !== id), total: Math.max(0, get().total - 1) });
  },

  addDocument: (doc) => {
    set({ documents: [doc, ...get().documents], total: get().total + 1 });
  },
}));

export function hasInProgressDocuments(documents: DocumentInfo[]): boolean {
  return documents.some((d) => (IN_PROGRESS_STATUSES as string[]).includes(d.status));
}
