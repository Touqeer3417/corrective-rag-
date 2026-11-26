const STYLES: Record<string, { bg: string; border: string; text: string; dot: string; label: string }> = {
  indexed: { bg: 'bg-emerald-500/10', border: 'border-emerald-500/20', text: 'text-emerald-400', dot: 'bg-emerald-400', label: 'Indexed' },
  pending: { bg: 'bg-slate-500/10', border: 'border-slate-500/30', text: 'text-slate-300', dot: 'bg-slate-400', label: 'Pending' },
  processing: { bg: 'bg-amber-500/10', border: 'border-amber-500/20', text: 'text-amber-400', dot: 'bg-amber-400', label: 'Processing' },
  error: { bg: 'bg-rose-500/10', border: 'border-rose-500/20', text: 'text-rose-400', dot: 'bg-rose-400', label: 'Error' },
  deleting: { bg: 'bg-rose-500/10', border: 'border-rose-500/20', text: 'text-rose-300', dot: 'bg-rose-300', label: 'Deleting' },
};

/** Document status chip. The label is text (never colour alone), so it is readable without colour vision. */
export default function StatusBadge({ status }: { status: string }) {
  const style = STYLES[status] ?? STYLES.pending;
  const animated = status === 'processing' || status === 'deleting';
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium ${style.bg} ${style.border} ${style.text}`}
    >
      <span aria-hidden="true" className={`h-1.5 w-1.5 rounded-full ${style.dot} ${animated ? 'animate-pulse' : ''}`} />
      {STYLES[status] ? style.label : status}
    </span>
  );
}
