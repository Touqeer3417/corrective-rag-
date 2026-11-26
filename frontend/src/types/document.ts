export type DocumentStatus = 'pending' | 'processing' | 'indexed' | 'error' | 'deleting';

export const IN_PROGRESS_STATUSES: DocumentStatus[] = ['pending', 'processing'];

export interface JobInfo {
  job_id: string;
  status: 'queued' | 'running' | 'succeeded' | 'failed';
  attempts: number;
  max_attempts: number;
  last_error?: string | null;
  created_at: string;
  finished_at?: string | null;
}

export interface DocumentInfo {
  document_id: string;
  filename: string;
  original_name: string;
  file_type: string;
  file_size: number;
  status: DocumentStatus | string;
  chunk_count: number;
  page_count?: number;
  created_at: string;
  updated_at: string;
  error_message?: string | null;
  job?: JobInfo | null;
}

export interface DocumentStats {
  total: number;
  by_status: Record<string, number>;
  total_chunks: number;
  total_bytes: number;
  last_indexed_at?: string | null;
}

export interface SystemStatus {
  ready: boolean;
  checks: Record<string, string>;
  queue: { depth: number | null; workers: number | null };
  version: string;
}

export interface Citation {
  citation_id: string;
  document_id: string;
  document_name: string;
  page_number?: number;
  chunk_id: string;
  text: string;
  score: number;
}
