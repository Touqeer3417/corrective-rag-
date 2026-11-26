import { API_BASE_URL, STREAM_IDLE_TIMEOUT_MS } from '../config';
import { authHeader, notifyUnauthorized } from './apiClient';
import { ApiError, apiErrorFromResponse, toApiError } from './apiError';

export interface Citation {
  citation_id: string;
  document_id?: string;
  document_name: string;
  page_number?: number | null;
  /** Every page the passage touches when it spans a page break. */
  pages?: number[] | null;
  score: number;
  text: string;
}

export interface StreamMetadata {
  retry_count?: number;
  transformed_query?: string | null;
  retrieval_score?: number;
  cached?: boolean;
  usage?: { total_ms?: number; request_id?: string } & Record<string, unknown>;
}

export interface StreamHandlers {
  onStatus?: (message: string) => void;
  onToken: (token: string) => void;
  onCitation?: (citation: Citation) => void;
  onMetadata?: (metadata: StreamMetadata) => void;
  /** Called at most once, before `onDone`, when the stream fails or is cut off. */
  onError: (error: ApiError) => void;
  /** Called exactly once when the stream has ended for any reason. */
  onDone: () => void;
}

interface SseEvent {
  type: string;
  content?: string;
  data?: unknown;
  code?: string;
  request_id?: string;
}

/** Incrementally parse a Server-Sent-Events byte stream (handles events split across chunks). */
export class SseParser {
  private buffer = '';

  push(chunk: string): SseEvent[] {
    this.buffer += chunk.replace(/\r\n/g, '\n');
    const events: SseEvent[] = [];
    let boundary = this.buffer.indexOf('\n\n');
    while (boundary !== -1) {
      const raw = this.buffer.slice(0, boundary);
      this.buffer = this.buffer.slice(boundary + 2);
      const event = SseParser.parseBlock(raw);
      if (event) events.push(event);
      boundary = this.buffer.indexOf('\n\n');
    }
    return events;
  }

  /** Flush a trailing event that was not terminated by a blank line. */
  flush(): SseEvent[] {
    const rest = this.buffer.trim();
    this.buffer = '';
    const event = rest ? SseParser.parseBlock(rest) : null;
    return event ? [event] : [];
  }

  private static parseBlock(block: string): SseEvent | null {
    const data = block
      .split('\n')
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trimStart())
      .join('\n');
    if (!data || data === '[DONE]') return null;
    try {
      const parsed = JSON.parse(data) as SseEvent;
      return parsed && typeof parsed.type === 'string' ? parsed : null;
    } catch {
      return null; // a malformed event must not kill the whole stream
    }
  }
}

/**
 * Stream an answer. Never throws: every failure is delivered through `onError` (once),
 * followed by `onDone`. Returns a function that cancels the request (user pressed "Stop").
 */
export function streamChat(question: string, handlers: StreamHandlers): () => void {
  const controller = new AbortController();
  let finished = false;
  let sawDone = false;
  let userAborted = false;
  let idleTimer: ReturnType<typeof setTimeout> | undefined;
  let timedOut = false;

  const finish = (error?: ApiError) => {
    if (finished) return;
    finished = true;
    if (idleTimer) clearTimeout(idleTimer);
    if (error) handlers.onError(error);
    handlers.onDone();
  };

  const armIdleTimer = () => {
    if (idleTimer) clearTimeout(idleTimer);
    idleTimer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, STREAM_IDLE_TIMEOUT_MS);
  };

  const dispatch = (event: SseEvent) => {
    switch (event.type) {
      case 'status':
        if (event.content) handlers.onStatus?.(event.content);
        break;
      case 'token':
        if (typeof event.content === 'string') handlers.onToken(event.content);
        break;
      case 'citation':
        handlers.onCitation?.(event.data as Citation);
        break;
      case 'metadata':
        handlers.onMetadata?.(event.data as StreamMetadata);
        break;
      case 'error':
        // Server-side failure delivered in-band (the message is already sanitised server-side).
        {
          const reference = event.request_id ? ` (reference ${event.request_id})` : '';
          finish(
            new ApiError({
              kind: 'http',
              // The HTTP status of a stream is 200; the failure only exists in-band.
              status: event.code === 'budget_exceeded' ? 429 : null,
              code: event.code ?? 'stream_error',
              requestId: event.request_id,
              serverMessage: `${event.content ?? 'Something went wrong while generating the answer.'}${event.code === 'budget_exceeded' ? '' : reference}`,
            }),
          );
        }
        controller.abort();
        break;
      case 'done':
        sawDone = true;
        break;
      default:
        break;
    }
  };

  (async () => {
    try {
      armIdleTimer();
      const response = await fetch(`${API_BASE_URL}/chat/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream', ...authHeader() },
        body: JSON.stringify({ question }),
        signal: controller.signal,
      });

      if (!response.ok) {
        let body: unknown;
        try {
          body = await response.json();
        } catch {
          body = undefined;
        }
        const headers: Record<string, unknown> = {};
        response.headers.forEach((value, key) => (headers[key] = value));
        const error = apiErrorFromResponse(response.status, body, headers);
        if (error.isUnauthorized) notifyUnauthorized();
        finish(error);
        return;
      }
      if (!response.body) {
        finish(new ApiError({ kind: 'interrupted' }));
        return;
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      const parser = new SseParser();
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        armIdleTimer();
        parser.push(decoder.decode(value, { stream: true })).forEach(dispatch);
        if (finished) return;
      }
      parser.push(decoder.decode()).forEach(dispatch);
      parser.flush().forEach(dispatch);
      if (finished) return;
      // The server always ends a healthy stream with a "done" event; anything else was cut off.
      finish(sawDone ? undefined : new ApiError({ kind: 'interrupted' }));
    } catch (error) {
      if (finished) return;
      if (timedOut) finish(new ApiError({ kind: 'timeout' }));
      else if (userAborted) finish();
      else finish(toApiError(error));
    }
  })();

  return () => {
    userAborted = true;
    controller.abort();
    // Resolve immediately so the UI does not wait for the aborted fetch to settle.
    finish();
  };
}
