import { ChangeEvent, DragEvent, KeyboardEvent, useId, useRef, useState } from 'react';
import { UploadCloud } from 'lucide-react';
import { ALLOWED_EXTENSIONS } from '../../config';

interface Props {
  disabled?: boolean;
  onFiles: (files: File[]) => void;
}

/**
 * Drag & drop target that is also a real button: it is focusable, announced by screen readers and
 * opens the file picker with Enter / Space (the old version was a click-only <div>).
 */
export default function Dropzone({ disabled = false, onFiles }: Props) {
  const [dragActive, setDragActive] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const hintId = useId();
  const accept = ALLOWED_EXTENSIONS.map((e) => `.${e}`).join(',');

  const open = () => {
    if (!disabled) inputRef.current?.click();
  };

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragActive(false);
    if (disabled) return;
    const dropped = Array.from(event.dataTransfer.files);
    if (dropped.length) onFiles(dropped);
  };

  const onDragOver = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    if (!disabled) setDragActive(true);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      open();
    }
  };

  const onSelect = (event: ChangeEvent<HTMLInputElement>) => {
    const selected = event.target.files ? Array.from(event.target.files) : [];
    if (selected.length) onFiles(selected);
    event.target.value = ''; // allow selecting the same file again
  };

  return (
    <div
      role="button"
      tabIndex={disabled ? -1 : 0}
      aria-disabled={disabled}
      aria-label="Upload documents: drag and drop files here, or press Enter to browse"
      aria-describedby={hintId}
      onClick={open}
      onKeyDown={onKeyDown}
      onDrop={onDrop}
      onDragOver={onDragOver}
      onDragLeave={(event) => {
        event.preventDefault();
        setDragActive(false);
      }}
      className={`group relative overflow-hidden rounded-2xl border-2 border-dashed p-12 text-center transition-all duration-500 ${
        disabled ? 'cursor-not-allowed opacity-70' : 'cursor-pointer'
      } ${
        dragActive
          ? 'border-cyan-400 bg-cyan-500/5 shadow-[0_0_30px_rgba(6,182,212,0.15)]'
          : 'border-slate-700/50 bg-slate-900/40 hover:border-slate-600 hover:bg-slate-800/30'
      }`}
    >
      {dragActive && <div aria-hidden="true" className="absolute inset-0 animate-pulse bg-gradient-to-r from-cyan-500/10 via-violet-500/10 to-emerald-500/10" />}

      <div className="relative">
        <div
          aria-hidden="true"
          className={`mx-auto mb-4 flex h-16 w-16 items-center justify-center rounded-2xl transition-all duration-300 ${
            dragActive
              ? 'scale-110 bg-cyan-500/20'
              : 'border border-slate-700/40 bg-slate-800/50 group-hover:border-cyan-500/20 group-hover:bg-cyan-500/5'
          }`}
        >
          <UploadCloud size={28} className={`transition-colors ${dragActive ? 'text-cyan-400' : 'text-slate-400 group-hover:text-cyan-400'}`} />
        </div>
        <p className={`text-base font-medium transition-colors ${dragActive ? 'text-cyan-400' : 'text-slate-300'}`}>
          {dragActive ? 'Drop files here!' : 'Drag & drop files here'}
        </p>
        <p id={hintId} className="mt-1 text-sm text-slate-400">
          or click to browse from your computer
        </p>
      </div>

      {/* input.click() dispatches a click that would bubble to the zone's onClick and re-open the picker */}
      <input
        ref={inputRef}
        type="file"
        multiple
        accept={accept}
        onChange={onSelect}
        onClick={(event) => event.stopPropagation()}
        disabled={disabled}
        tabIndex={-1}
        aria-hidden="true"
        className="sr-only"
      />
    </div>
  );
}
