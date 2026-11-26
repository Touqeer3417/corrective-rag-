import { File as FileIcon, FileType2, Loader2, X } from 'lucide-react';
import { formatMegabytes } from './uploadUtils';

interface Props {
  files: File[];
  totalSize: number;
  uploading: boolean;
  onRemove: (index: number) => void;
  onUpload: () => void;
}

/** Files chosen but not yet uploaded, with the upload action. */
export default function FileQueue({ files, totalSize, uploading, onRemove, onUpload }: Props) {
  if (files.length === 0) return null;

  return (
    <section
      aria-labelledby="selected-files-heading"
      className="animate-in overflow-hidden rounded-2xl border border-slate-700/50 bg-slate-900/40 shadow-[0_0_40px_rgba(0,0,0,0.2)] backdrop-blur-xl"
    >
      <div className="flex items-center justify-between border-b border-slate-700/40 px-6 py-4">
        <div className="flex items-center gap-3">
          <FileType2 size={18} className="text-violet-400" aria-hidden="true" />
          <h3 id="selected-files-heading" className="font-semibold text-slate-200">
            Selected Files ({files.length})
          </h3>
        </div>
        <span className="text-xs text-slate-400">{formatMegabytes(totalSize)} MB total</span>
      </div>

      <ul className="custom-scrollbar max-h-64 space-y-2 overflow-y-auto p-4">
        {files.map((file, index) => (
          <li
            key={`${file.name}-${file.size}-${index}`}
            className="group flex items-center justify-between rounded-xl border border-slate-700/30 bg-slate-800/30 p-3 transition-all hover:border-slate-600"
          >
            <div className="flex min-w-0 items-center gap-3">
              <div className="shrink-0 rounded-lg bg-slate-700/30 p-2">
                <FileIcon size={16} className="text-cyan-400" aria-hidden="true" />
              </div>
              <div className="min-w-0">
                <p className="truncate text-sm font-medium text-slate-200">{file.name}</p>
                <p className="text-xs text-slate-400">
                  {(file.size / 1024).toFixed(1)} KB · {file.type || 'Unknown type'}
                </p>
              </div>
            </div>
            <button
              type="button"
              disabled={uploading}
              onClick={(event) => {
                event.stopPropagation();
                onRemove(index);
              }}
              aria-label={`Remove ${file.name}`}
              className="rounded-lg p-1.5 text-slate-400 opacity-0 transition-all hover:bg-rose-500/10 hover:text-rose-400 focus:opacity-100 disabled:cursor-not-allowed disabled:opacity-30 group-focus-within:opacity-100 group-hover:opacity-100"
            >
              <X size={14} aria-hidden="true" />
            </button>
          </li>
        ))}
      </ul>

      <div className="border-t border-slate-700/40 px-6 py-4">
        <button
          type="button"
          onClick={onUpload}
          disabled={uploading}
          className="flex w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-cyan-700 to-violet-600 py-3 font-medium text-white transition-all duration-300 hover:scale-[1.01] hover:shadow-[0_0_25px_rgba(6,182,212,0.3)] active:scale-[0.99] disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:scale-100"
        >
          {uploading && <Loader2 className="animate-spin" size={18} aria-hidden="true" />}
          {uploading ? 'Uploading file...' : `Upload ${files.length} File${files.length > 1 ? 's' : ''}`}
        </button>
      </div>
    </section>
  );
}
