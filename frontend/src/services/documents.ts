import { UPLOAD_TIMEOUT_MS } from '../config';
import { DocumentInfo, DocumentStats, SystemStatus } from '../types/document';
import { api } from './apiClient';

export interface UploadResponse {
  success: boolean;
  message?: string;
  data?: {
    document_id: string;
    job_id?: string | null;
    filename: string;
    file_size: number;
    status: string;
    duplicate?: boolean;
  };
}

export async function uploadDocument(file: File, signal?: AbortSignal): Promise<UploadResponse> {
  const formData = new FormData();
  formData.append('file', file);
  // Content-Type (with the multipart boundary) is set by the browser/axios.
  const res = await api.post<UploadResponse>('/documents/upload', formData, { timeout: UPLOAD_TIMEOUT_MS, signal });
  return res.data;
}

export async function listDocuments(limit = 100): Promise<{ documents: DocumentInfo[]; total: number }> {
  const res = await api.get<{ documents: DocumentInfo[]; total: number }>('/documents', { params: { limit } });
  return res.data;
}

export async function getDocument(id: string, signal?: AbortSignal): Promise<DocumentInfo> {
  const res = await api.get<DocumentInfo>(`/documents/${encodeURIComponent(id)}`, { signal });
  return res.data;
}

export async function getDocumentStats(): Promise<DocumentStats> {
  const res = await api.get<DocumentStats>('/documents/stats');
  return res.data;
}

export async function deleteDocument(id: string): Promise<{ document_id: string; deleted: boolean; message: string }> {
  const res = await api.delete(`/documents/${encodeURIComponent(id)}`);
  return res.data;
}

export async function reindexDocument(id: string): Promise<void> {
  await api.post(`/documents/${encodeURIComponent(id)}/reindex`);
}

export async function getSystemStatus(): Promise<SystemStatus> {
  const res = await api.get<SystemStatus>('/system/status');
  return res.data;
}
