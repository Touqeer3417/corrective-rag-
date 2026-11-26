/** Relative "time ago" label used in lists. */
export function formatDate(dateString?: string): string {
  if (!dateString) return 'Recently';
  const diff = Date.now() - new Date(dateString).getTime();
  const hours = Math.floor(diff / (1000 * 60 * 60));
  if (hours < 1) return 'Just now';
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

/** "Page 3", "Pages 2–3" (passage spans a page break) or "Page N/A". */
export function formatPages(page?: number | null, pages?: number[] | null): string {
  const list = pages && pages.length > 1 ? [...pages].sort((a, b) => a - b) : null;
  if (list) return `Pages ${list[0]}–${list[list.length - 1]}`;
  return `Page ${page || 'N/A'}`;
}
