import { FormEvent, useCallback, useEffect, useRef, useState } from 'react';
import { BookOpen, Brain, ChevronDown, ChevronUp, Clock, Loader2, Send, Sparkles, Zap } from 'lucide-react';
import ErrorBanner from '../components/ErrorBanner';
import { useReducedMotion } from '../hooks/useReducedMotion';
import { ApiError } from '../services/apiError';
import { Citation, streamChat } from '../services/chat';
import { formatPages } from '../utils/format';

const SUGGESTIONS = ['What is the leave policy?', 'Company handbook summary', 'IT guidelines'];
const MAX_QUESTION_LENGTH = 2000; // mirrors the API limit

export default function ChatPage() {
  const [question, setQuestion] = useState('');
  const [askedQuestion, setAskedQuestion] = useState('');
  const [answer, setAnswer] = useState('');
  const [citations, setCitations] = useState<Citation[]>([]);
  const [loading, setLoading] = useState(false);
  const [statusText, setStatusText] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [expandedCitation, setExpandedCitation] = useState<string | null>(null);
  const [responseTime, setResponseTime] = useState<number | null>(null);
  const abortRef = useRef<(() => void) | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const startTimeRef = useRef(0);
  const reducedMotion = useReducedMotion();

  useEffect(() => {
    bottomRef.current?.scrollIntoView?.({ behavior: reducedMotion ? 'auto' : 'smooth' });
  }, [answer, citations, error, reducedMotion]);

  // Cancel an in-flight request when leaving the page (stops the server paying for unused tokens).
  useEffect(() => () => abortRef.current?.(), []);

  const ask = useCallback((text: string) => {
    const trimmed = text.trim();
    if (!trimmed) return;
    setLoading(true);
    setAskedQuestion(trimmed);
    setAnswer('');
    setCitations([]);
    setError(null);
    setStatusText('Searching documents...');
    setExpandedCitation(null);
    setResponseTime(null);
    startTimeRef.current = Date.now();

    abortRef.current = streamChat(trimmed, {
      onStatus: setStatusText,
      onToken: (token) => {
        setStatusText(null);
        setAnswer((previous) => previous + token);
      },
      onCitation: (citation) => setCitations((previous) => [...previous, citation]),
      onError: (streamError) => setError(streamError),
      onDone: () => {
        setResponseTime((Date.now() - startTimeRef.current) / 1000);
        setStatusText(null);
        setLoading(false);
      },
    });
  }, []);

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (loading) return;
    ask(question);
  };

  const handleStop = () => abortRef.current?.();

  const toggleCitation = (id: string) => setExpandedCitation((previous) => (previous === id ? null : id));

  const showEmpty = !answer && !loading && !error;

  return (
    <div className="mx-auto flex h-[calc(100vh-4rem)] max-w-4xl flex-col px-4 py-6">
      <div className="mb-6 flex items-center gap-3">
        <div className="relative">
          <div aria-hidden="true" className="absolute inset-0 rounded-full bg-cyan-500/20 blur-xl" />
          <Brain className="relative h-8 w-8 text-cyan-400" aria-hidden="true" />
        </div>
        <div>
          <h1 className="bg-gradient-to-r from-cyan-400 via-violet-400 to-emerald-400 bg-clip-text text-2xl font-bold text-transparent">Document Search</h1>
          <p className="mt-0.5 text-xs text-slate-400">Ask anything about your documents</p>
        </div>
      </div>

      <div className="relative mb-4 flex-1 overflow-hidden rounded-2xl border border-slate-700/50 bg-slate-900/40 backdrop-blur-xl">
        <div
          aria-hidden="true"
          className="absolute inset-0 opacity-[0.03]"
          style={{ backgroundImage: 'radial-gradient(circle at 1px 1px, rgba(148,163,184,1) 1px, transparent 0)', backgroundSize: '24px 24px' }}
        />

        <div className="custom-scrollbar relative h-full space-y-6 overflow-y-auto p-6">
          {showEmpty && (
            <div className="flex min-h-[400px] flex-1 items-center justify-center">
              <div className="space-y-4 text-center">
                <div className="relative inline-block">
                  <div aria-hidden="true" className="absolute inset-0 animate-pulse rounded-full bg-cyan-500/10 blur-2xl" />
                  <BookOpen size={56} className="relative mx-auto text-slate-500" aria-hidden="true" />
                </div>
                <div>
                  <p className="text-lg font-medium text-slate-300">Ready to search your documents</p>
                  <p className="mt-1 text-sm text-slate-400">Ask a question and I&apos;ll find the answer from your knowledge base</p>
                </div>
                <div className="mt-4 flex flex-wrap justify-center gap-2">
                  {SUGGESTIONS.map((suggestion) => (
                    <button
                      key={suggestion}
                      type="button"
                      onClick={() => setQuestion(suggestion)}
                      className="rounded-full border border-slate-700/60 bg-slate-800/50 px-3 py-1.5 text-xs text-slate-300 transition-all duration-300 hover:border-cyan-500/30 hover:bg-cyan-500/5 hover:text-cyan-400"
                    >
                      {suggestion}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          )}

          {askedQuestion && (answer || loading || error) && (
            <div className="animate-in flex justify-end">
              <div className="max-w-[80%] rounded-2xl rounded-tr-sm border border-cyan-500/20 bg-gradient-to-br from-cyan-500/20 to-violet-500/20 px-5 py-3 backdrop-blur-sm">
                <p className="break-words text-sm leading-relaxed text-slate-100">{askedQuestion}</p>
              </div>
            </div>
          )}

          {answer && (
            <section aria-label="Answer" className="animate-in space-y-4">
              <div className="mb-2 flex items-center gap-2">
                <Sparkles size={14} className="text-violet-400" aria-hidden="true" />
                <h2 className="text-xs font-semibold uppercase tracking-wider text-violet-400">Answer</h2>
                {responseTime !== null && (
                  <span className="ml-auto flex items-center gap-1 rounded-full border border-slate-700/40 bg-slate-800/60 px-2 py-0.5 text-[10px] font-medium text-slate-300">
                    <Clock size={10} aria-hidden="true" />
                    {responseTime.toFixed(2)}s
                  </span>
                )}
              </div>
              {/* Streaming text is announced politely as it arrives. */}
              <div aria-live="polite" aria-busy={loading} className="rounded-2xl border border-slate-700/40 bg-slate-800/30 p-5 shadow-[inset_0_1px_0_rgba(255,255,255,0.03)] backdrop-blur-sm">
                <div className="whitespace-pre-wrap text-[15px] leading-relaxed text-slate-200">
                  {answer}
                  {loading && <span aria-hidden="true" className="ml-0.5 inline-block h-4 w-1.5 animate-pulse rounded-sm bg-cyan-400" />}
                </div>
              </div>
            </section>
          )}

          {loading && !answer && (
            <div role="status" className="flex animate-pulse items-center gap-3 text-slate-400">
              <div aria-hidden="true" className="h-2 w-2 animate-bounce rounded-full bg-cyan-400" style={{ animationDelay: '0ms' }} />
              <div aria-hidden="true" className="h-2 w-2 animate-bounce rounded-full bg-violet-400" style={{ animationDelay: '150ms' }} />
              <div aria-hidden="true" className="h-2 w-2 animate-bounce rounded-full bg-emerald-400" style={{ animationDelay: '300ms' }} />
              <span className="ml-2 text-sm">{statusText ?? 'Searching documents...'}</span>
            </div>
          )}
          {loading && answer && statusText && <p className="sr-only" role="status">{statusText}</p>}

          {error && (
            <div className="space-y-2">
              {answer && <p className="text-xs text-amber-300">The response was cut off. What you see above is incomplete.</p>}
              <ErrorBanner message={error.userMessage} onRetry={error.kind === 'http' && error.status === 403 ? undefined : () => ask(askedQuestion)} retryLabel="Ask again" />
            </div>
          )}

          {citations.length > 0 && (
            <section aria-label="Sources" className="animate-in space-y-3">
              <div className="mb-1 flex items-center gap-2">
                <Zap size={14} className="text-amber-400" aria-hidden="true" />
                <h2 className="text-xs font-semibold uppercase tracking-wider text-amber-400">{citations.length > 1 ? 'Sources' : 'Source'}</h2>
              </div>
              {citations.map((citation) => {
                const open = expandedCitation === citation.citation_id;
                const panelId = `citation-${citation.citation_id}`;
                return (
                  <div key={citation.citation_id} className="overflow-hidden rounded-xl border border-slate-700/40 bg-slate-800/30 shadow-[inset_0_1px_0_rgba(255,255,255,0.03)] backdrop-blur-sm">
                    <button
                      type="button"
                      onClick={() => toggleCitation(citation.citation_id)}
                      aria-expanded={open}
                      aria-controls={panelId}
                      className="group flex w-full items-center justify-between px-5 py-4 transition-all duration-300 hover:bg-slate-700/20"
                    >
                      <div className="flex min-w-0 items-center gap-3">
                        <div className="rounded-lg border border-amber-500/20 bg-amber-500/10 p-2">
                          <BookOpen size={16} className="text-amber-400" aria-hidden="true" />
                        </div>
                        <div className="min-w-0 text-left">
                          <span className="truncate text-sm font-medium text-slate-200 transition-colors group-hover:text-amber-300">{citation.document_name}</span>
                          <span className="ml-2 text-sm text-slate-400">· {formatPages(citation.page_number, citation.pages)}</span>
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-3">
                        <span className="rounded-full border border-emerald-500/20 bg-emerald-500/10 px-2.5 py-1 text-xs font-semibold text-emerald-400">
                          {(citation.score * 100).toFixed(1)}% match
                        </span>
                        {open ? <ChevronUp size={16} className="text-slate-400" aria-hidden="true" /> : <ChevronDown size={16} className="text-slate-400" aria-hidden="true" />}
                      </div>
                    </button>
                    {open && (
                      <div id={panelId} className="animate-in border-t border-slate-700/40 bg-slate-800/20 px-5 py-4">
                        <p className="border-l-2 border-amber-500/40 pl-4 text-sm italic leading-relaxed text-slate-300">&ldquo;{citation.text}&rdquo;</p>
                      </div>
                    )}
                  </div>
                );
              })}
            </section>
          )}

          <div ref={bottomRef} />
        </div>
      </div>

      <form onSubmit={handleSubmit} className="group relative">
        <div aria-hidden="true" className="absolute -inset-0.5 rounded-2xl bg-gradient-to-r from-cyan-500/20 via-violet-500/20 to-emerald-500/20 opacity-0 blur transition duration-500 group-focus-within:opacity-100" />
        <div className="relative flex gap-3 rounded-2xl border border-slate-700/60 bg-slate-900/80 p-2 shadow-2xl backdrop-blur-xl">
          <label htmlFor="chat-question" className="sr-only">
            Ask a question about your documents
          </label>
          <input
            id="chat-question"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="What is the company leave policy?"
            maxLength={MAX_QUESTION_LENGTH}
            autoComplete="off"
            className="flex-1 rounded-xl border-none bg-transparent px-4 py-3 text-sm text-slate-100 placeholder-slate-400"
            disabled={loading}
          />
          {loading ? (
            <button
              type="button"
              onClick={handleStop}
              aria-label="Stop generating the answer"
              className="flex items-center gap-2 rounded-xl border border-red-500/20 bg-red-500/10 px-5 py-2.5 text-sm font-medium text-red-300 transition-all duration-300 hover:bg-red-500/20"
            >
              <Loader2 className="animate-spin" size={16} aria-hidden="true" /> Stop
            </button>
          ) : (
            <button
              type="submit"
              disabled={!question.trim()}
              className="flex items-center gap-2 rounded-xl bg-gradient-to-r from-cyan-700 to-violet-600 px-5 py-2.5 text-sm font-medium text-white transition-all duration-300 hover:scale-[1.02] hover:shadow-[0_0_20px_rgba(6,182,212,0.3)] active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:scale-100 disabled:hover:shadow-none"
            >
              <Send size={16} aria-hidden="true" /> Ask
            </button>
          )}
        </div>
      </form>
    </div>
  );
}
