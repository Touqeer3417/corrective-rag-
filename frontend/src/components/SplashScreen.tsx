import { Brain } from 'lucide-react';

/**
 * Branded loading screen shown only while the app is genuinely busy (restoring the session).
 *
 * Replaces the previous 3.8 s forced intro (100-particle canvas with an O(n^2) connection pass,
 * a mousemove -> setState render loop, blur filters). It is now:
 *   - purely declarative CSS (no canvas, no timers, no per-frame JavaScript),
 *   - gone as soon as the work is done (no artificial delay),
 *   - static under `prefers-reduced-motion` (see index.css).
 */
export default function SplashScreen() {
  return (
    <div
      role="status"
      aria-live="polite"
      aria-label="Loading CRAG Search"
      className="fixed inset-0 z-[9999] flex flex-col items-center justify-center"
      style={{ background: 'radial-gradient(ellipse at center, #0f172a 0%, #020617 55%, #000000 100%)' }}
    >
      <div className="relative mb-6">
        <div className="absolute inset-0 rounded-full bg-cyan-500/20 blur-xl" aria-hidden="true" />
        <Brain className="splash-logo relative text-cyan-300" size={56} aria-hidden="true" />
      </div>
      <h1 className="bg-gradient-to-r from-cyan-300 via-violet-300 to-emerald-300 bg-clip-text text-5xl font-black tracking-tight text-transparent">
        CRAG
      </h1>
      <p className="mt-2 text-lg font-light tracking-wide text-slate-300">Intelligent Document Search</p>
      <div className="mt-8 h-1.5 w-64 overflow-hidden rounded-full border border-slate-700/30 bg-slate-800/70" aria-hidden="true">
        <div className="splash-bar h-full w-1/3 rounded-full bg-gradient-to-r from-cyan-500 via-violet-500 to-emerald-500" />
      </div>
      <span className="sr-only">Loading…</span>
    </div>
  );
}
