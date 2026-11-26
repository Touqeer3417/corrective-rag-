import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { configureApiClient } from '../services/apiClient';
import { ApiError } from '../services/apiError';
import { SseParser, StreamHandlers, streamChat } from '../services/chat';

const encoder = new TextEncoder();

/** A fetch() response whose body is delivered in the given chunks (optionally ending abruptly). */
function streamResponse(chunks: string[], options: { error?: Error; hold?: boolean } = {}): Response {
  let index = 0;
  const body = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (index < chunks.length) {
        controller.enqueue(encoder.encode(chunks[index++]));
      } else if (options.error) {
        controller.error(options.error);
      } else if (!options.hold) {
        controller.close();
      }
    },
  });
  return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
}

const sse = (data: unknown) => `data: ${JSON.stringify(data)}\n\n`;

function handlers() {
  const calls = { tokens: [] as string[], citations: [] as unknown[], metadata: [] as unknown[], errors: [] as ApiError[], statuses: [] as string[], done: 0 };
  const h: StreamHandlers = {
    onStatus: (m) => calls.statuses.push(m),
    onToken: (t) => calls.tokens.push(t),
    onCitation: (c) => calls.citations.push(c),
    onMetadata: (m) => calls.metadata.push(m),
    onError: (e) => calls.errors.push(e),
    onDone: () => (calls.done += 1),
  };
  return { calls, h };
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

describe('streamChat', () => {
  beforeEach(() => configureApiClient({ getToken: () => 'tok-abc', onUnauthorized: () => undefined }));
  afterEach(() => vi.unstubAllGlobals());

  it('delivers status, tokens, citations and metadata, then completes exactly once', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      streamResponse([
        sse({ type: 'status', content: 'Searching documents...' }),
        sse({ type: 'token', content: 'Hello ' }),
        sse({ type: 'token', content: 'world' }),
        sse({ type: 'citation', data: { citation_id: 'c1', document_name: 'a.pdf', pages: [2, 3], score: 0.9, text: 't' } }),
        sse({ type: 'metadata', data: { cached: false } }),
        sse({ type: 'done' }),
      ]),
    );
    vi.stubGlobal('fetch', fetchMock);
    const { calls, h } = handlers();
    streamChat('question?', h);
    await settle();

    expect(calls.statuses).toEqual(['Searching documents...']);
    expect(calls.tokens.join('')).toBe('Hello world');
    expect(calls.citations).toHaveLength(1);
    expect(calls.metadata).toEqual([{ cached: false }]);
    expect(calls.errors).toHaveLength(0);
    expect(calls.done).toBe(1);

    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/chat\/stream$/);
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer tok-abc');
    expect(JSON.parse(init.body as string)).toEqual({ question: 'question?' });
  });

  it('reassembles events that are split across network chunks', async () => {
    const whole = sse({ type: 'token', content: 'split-token' }) + sse({ type: 'done' });
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse([whole.slice(0, 11), whole.slice(11, 30), whole.slice(30)])));
    const { calls, h } = handlers();
    streamChat('q', h);
    await settle();
    expect(calls.tokens).toEqual(['split-token']);
    expect(calls.errors).toHaveLength(0);
  });

  it('ignores malformed events instead of dying', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse(['data: {not json}\n\n', 'data: [DONE]\n\n', sse({ type: 'token', content: 'ok' }), sse({ type: 'done' })])));
    const { calls, h } = handlers();
    streamChat('q', h);
    await settle();
    expect(calls.tokens).toEqual(['ok']);
    expect(calls.errors).toHaveLength(0);
  });

  it('surfaces in-band server errors once (with the request id) and keeps the partial answer', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(streamResponse([sse({ type: 'token', content: 'Partial ' }), sse({ type: 'error', code: 'upstream_error', content: 'Something went wrong while generating the answer.', request_id: 'req-1' }), sse({ type: 'done' })])),
    );
    const { calls, h } = handlers();
    streamChat('q', h);
    await settle();
    expect(calls.tokens).toEqual(['Partial ']);
    expect(calls.errors).toHaveLength(1);
    expect(calls.errors[0].code).toBe('upstream_error');
    expect(calls.errors[0].requestId).toBe('req-1');
    expect(calls.errors[0].userMessage).toMatch(/something went wrong/i);
    expect(calls.done).toBe(1);
  });

  it('reports budget errors as rate-limit style failures', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse([sse({ type: 'error', code: 'budget_exceeded', content: 'Your daily usage allowance has been reached.' }), sse({ type: 'done' })])));
    const { calls, h } = handlers();
    streamChat('q', h);
    await settle();
    expect(calls.errors[0].status).toBe(429);
    expect(calls.errors[0].userMessage).toBe('Your daily usage allowance has been reached.');
  });

  it('handles HTTP error responses (429) with Retry-After', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: 'Too many', code: 'rate_limited' }), { status: 429, headers: { 'Retry-After': '17', 'Content-Type': 'application/json' } })));
    const { calls, h } = handlers();
    streamChat('q', h);
    await settle();
    expect(calls.errors).toHaveLength(1);
    expect(calls.errors[0].userMessage).toContain('17s');
    expect(calls.done).toBe(1);
  });

  it('handles HTTP 500 without leaking the body and tolerates non-JSON bodies', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('<html>nginx bad gateway</html>', { status: 502 })));
    const { calls, h } = handlers();
    streamChat('q', h);
    await settle();
    expect(calls.errors[0].userMessage).toMatch(/server had a problem/i);
    expect(calls.errors[0].userMessage).not.toContain('nginx');
  });

  it('signs the user out when the server answers 401', async () => {
    const onUnauthorized = vi.fn();
    configureApiClient({ getToken: () => 'expired', onUnauthorized });
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: 'Invalid or expired token', code: 'unauthorized' }), { status: 401 })));
    const { calls, h } = handlers();
    streamChat('q', h);
    await settle();
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
    expect(calls.errors[0].status).toBe(401);
  });

  it('reports a network failure', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));
    const { calls, h } = handlers();
    streamChat('q', h);
    await settle();
    expect(calls.errors[0].kind).toBe('network');
    expect(calls.done).toBe(1);
  });

  it('flags a stream that is cut off before the "done" event as interrupted', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse([sse({ type: 'token', content: 'half an ans' })])));
    const { calls, h } = handlers();
    streamChat('q', h);
    await settle();
    expect(calls.tokens).toEqual(['half an ans']);
    expect(calls.errors).toHaveLength(1);
    expect(calls.errors[0].kind).toBe('interrupted');
  });

  it('flags a connection that dies mid-stream', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse([sse({ type: 'token', content: 'x' })], { error: new TypeError('network error') })));
    const { calls, h } = handlers();
    streamChat('q', h);
    await settle();
    expect(calls.errors).toHaveLength(1);
    expect(calls.done).toBe(1);
  });

  it('treats the user pressing Stop as a clean end, not an error', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((_url: string, init: RequestInit) => {
        const response = streamResponse([sse({ type: 'token', content: 'a' })], { hold: true });
        init.signal?.addEventListener('abort', () => undefined);
        return Promise.resolve(response);
      }),
    );
    const { calls, h } = handlers();
    const stop = streamChat('q', h);
    await settle();
    stop();
    await settle();
    expect(calls.errors).toHaveLength(0);
    expect(calls.done).toBe(1);
    stop(); // idempotent
    expect(calls.done).toBe(1);
  });

  it('aborts a silent stream after the idle timeout', async () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((_url: string, init: RequestInit) => new Promise((_resolve, reject) => init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError'))))),
    );
    const { calls, h } = handlers();
    streamChat('q', h);
    await vi.advanceTimersByTimeAsync(61_000);
    expect(calls.errors).toHaveLength(1);
    expect(calls.errors[0].kind).toBe('timeout');
    expect(calls.done).toBe(1);
  });
});

describe('SseParser', () => {
  it('handles CRLF line endings and a trailing event without a blank line', () => {
    const parser = new SseParser();
    expect(parser.push('data: {"type":"token","content":"a"}\r\n\r\ndata: {"type":"done"}')).toHaveLength(1);
    expect(parser.flush()).toEqual([{ type: 'done' }]);
  });
});
