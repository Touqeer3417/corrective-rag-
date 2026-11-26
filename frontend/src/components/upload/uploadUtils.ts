import { ALLOWED_EXTENSIONS, MAX_UPLOAD_MB } from '../../config';

/** Lifecycle of one uploaded file as shown to the user. */
export type UploadStatus = 'uploading' | 'queued' | 'processing' | 'success' | 'error';

export interface UploadResult {
  id: string;
  name: string;
  status: UploadStatus;
  message: string;
  documentId?: string;
}

export function extensionOf(name: string): string {
  const dot = name.lastIndexOf('.');
  return dot >= 0 ? name.slice(dot + 1).toLowerCase() : '';
}

/**
 * Client-side pre-check so obviously wrong files fail instantly with a clear message.
 * (The server validates again - type, size, and file content - and is the authority.)
 */
export function validateFile(file: File): string | null {
  if (!(ALLOWED_EXTENSIONS as readonly string[]).includes(extensionOf(file.name))) {
    return `Unsupported file type. Allowed: ${ALLOWED_EXTENSIONS.map((e) => e.toUpperCase()).join(', ')}.`;
  }
  if (file.size === 0) return 'The file is empty.';
  if (file.size > MAX_UPLOAD_MB * 1024 * 1024) return `The file is larger than ${MAX_UPLOAD_MB} MB.`;
  return null;
}

export function formatMegabytes(bytes: number): string {
  return (bytes / 1024 / 1024).toFixed(2);
}

export interface ResultStyles {
  container: string;
  iconBackground: string;
  text: string;
  badge: string;
}

export function getResultStyles(status: UploadStatus): ResultStyles {
  if (status === 'success') {
    return {
      container: 'border-emerald-500/20 bg-emerald-500/5 hover:bg-emerald-500/10',
      iconBackground: 'bg-emerald-500/10',
      text: 'text-emerald-300',
      badge: 'bg-emerald-500/10 text-emerald-400 border border-emerald-500/20',
    };
  }
  if (status === 'error') {
    return {
      container: 'border-rose-500/20 bg-rose-500/5 hover:bg-rose-500/10',
      iconBackground: 'bg-rose-500/10',
      text: 'text-rose-300',
      badge: 'bg-rose-500/10 text-rose-400 border border-rose-500/20',
    };
  }
  return {
    container: 'border-amber-500/20 bg-amber-500/5 hover:bg-amber-500/10',
    iconBackground: 'bg-amber-500/10',
    text: 'text-amber-300',
    badge: 'bg-amber-500/10 text-amber-400 border border-amber-500/20',
  };
}

export function getResultLabel(status: UploadStatus): string {
  switch (status) {
    case 'uploading':
      return 'Uploading';
    case 'queued':
      return 'Queued';
    case 'processing':
      return 'Processing';
    case 'success':
      return 'Indexed';
    default:
      return 'Failed';
  }
}

export const IN_FLIGHT: UploadStatus[] = ['queued', 'processing'];
