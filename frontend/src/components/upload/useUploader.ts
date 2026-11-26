import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { DOCUMENT_POLL_MS } from '../../config';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage } from '../../services/apiError';
import { getDocument, uploadDocument } from '../../services/documents';
import { useDocumentStore } from '../../stores/documentStore';
import { IN_FLIGHT, UploadResult, UploadStatus, validateFile } from './uploadUtils';

let counter = 0;
const nextId = () => `upload-${Date.now()}-${counter++}`;

/**
 * State machine behind the upload page:
 *   selected files -> upload one by one -> server accepts (202) -> poll the document until it is
 *   indexed or failed.  Invalid files are reported immediately and never sent.
 */
export function useUploader(callbacks?: { onSummary?: (accepted: number, failed: number) => void }) {
  const [files, setFiles] = useState<File[]>([]);
  const [uploading, setUploading] = useState(false);
  const [results, setResults] = useState<UploadResult[]>([]);
  const fetchDocuments = useDocumentStore((s) => s.fetchDocuments);
  const abortRef = useRef<AbortController | null>(null);
  const onSummary = useRef(callbacks?.onSummary);
  onSummary.current = callbacks?.onSummary;

  useEffect(() => () => abortRef.current?.abort(), []);

  const patchResult = useCallback((id: string, patch: Partial<UploadResult>) => {
    setResults((previous) => previous.map((r) => (r.id === id ? { ...r, ...patch } : r)));
  }, []);

  const addFiles = useCallback((incoming: File[]) => {
    const rejected: UploadResult[] = [];
    const accepted: File[] = [];
    for (const file of incoming) {
      const problem = validateFile(file);
      if (problem) rejected.push({ id: nextId(), name: file.name, status: 'error', message: problem });
      else accepted.push(file);
    }
    if (rejected.length) setResults((previous) => [...previous, ...rejected]);
    if (accepted.length) {
      setFiles((previous) => {
        const known = new Set(previous.map((f) => `${f.name}:${f.size}`));
        return [...previous, ...accepted.filter((f) => !known.has(`${f.name}:${f.size}`))];
      });
    }
  }, []);

  const removeFile = useCallback(
    (index: number) => {
      if (uploading) return;
      setFiles((previous) => previous.filter((_, i) => i !== index));
    },
    [uploading],
  );

  const upload = useCallback(async () => {
    if (files.length === 0 || uploading) return;
    const batch = files;
    const controller = new AbortController();
    abortRef.current = controller;
    setUploading(true);
    setResults((previous) => previous.filter((r) => r.status !== 'success' && r.status !== 'error'));
    let accepted = 0;
    let failed = 0;

    try {
      for (const file of batch) {
        const id = nextId();
        setResults((previous) => [...previous, { id, name: file.name, status: 'uploading', message: 'Uploading…' }]);
        try {
          const response = await uploadDocument(file, controller.signal);
          const data = response.data;
          const indexed = data?.status === 'indexed';
          const status: UploadStatus = indexed ? 'success' : data?.status === 'processing' ? 'processing' : 'queued';
          accepted += 1;
          patchResult(id, {
            status,
            documentId: data?.document_id,
            message: data?.duplicate
              ? 'This file was uploaded before; showing the existing document.'
              : indexed
                ? 'Uploaded & indexed successfully.'
                : 'Uploaded. Indexing runs in the background.',
          });
        } catch (error) {
          failed += 1;
          patchResult(id, { status: 'error', message: errorMessage(error) });
        }
      }
    } finally {
      setUploading(false);
      setFiles([]);
      onSummary.current?.(accepted, failed);
      if (accepted > 0) void fetchDocuments({ silent: true });
    }
  }, [files, uploading, patchResult, fetchDocuments]);

  const clearResults = useCallback(() => setResults([]), []);

  // ---- follow accepted documents until indexing finishes (or fails) -------
  const inFlight = useMemo(() => results.filter((r) => IN_FLIGHT.includes(r.status) && r.documentId), [results]);
  const poll = useCallback(async () => {
    const updates = await Promise.all(
      inFlight.map(async (result) => {
        try {
          return { result, doc: await getDocument(result.documentId as string) };
        } catch {
          return null; // transient: try again on the next tick
        }
      }),
    );
    let finished = false;
    for (const update of updates) {
      if (!update) continue;
      const { result, doc } = update;
      if (doc.status === 'indexed') {
        finished = true;
        patchResult(result.id, { status: 'success', message: `Indexed successfully (${doc.chunk_count} chunks).` });
      } else if (doc.status === 'error') {
        finished = true;
        patchResult(result.id, { status: 'error', message: doc.error_message || 'Indexing failed.' });
      } else if (doc.status === 'processing' && result.status !== 'processing') {
        patchResult(result.id, { status: 'processing', message: 'Indexing in progress…' });
      }
    }
    if (finished) void fetchDocuments({ silent: true });
  }, [inFlight, patchResult, fetchDocuments]);

  usePolling(() => void poll(), DOCUMENT_POLL_MS, inFlight.length > 0);

  const totalSize = useMemo(() => files.reduce((total, file) => total + file.size, 0), [files]);

  return { files, results, uploading, totalSize, addFiles, removeFile, upload, clearResults };
}
