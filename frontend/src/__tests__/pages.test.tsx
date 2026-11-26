import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../services/apiError';
import { doc, mockApi, renderWithProviders, resetStores, signIn } from '../test/utils';

// Poll quickly in tests (the real default is 3 s).
vi.mock('../config', async (importOriginal) => ({ ...(await importOriginal<typeof import('../config')>()), DOCUMENT_POLL_MS: 30 }));

beforeEach(() => {
  resetStores();
  signIn('admin');
});

const READY = { ready: true, checks: { database: 'ok' }, queue: { depth: 0, workers: 1 }, version: '1.0.0' };

describe('Dashboard', () => {
  async function renderDashboard(handler: Parameters<typeof mockApi>[0]) {
    mockApi(handler);
    const { default: Dashboard } = await import('../pages/Dashboard');
    return renderWithProviders(<Dashboard />);
  }

  it('shows real numbers from the API and none of the old hardcoded values', async () => {
    await renderDashboard((config) => {
      if (config.url === '/documents/stats') return { data: { total: 8, by_status: { indexed: 6, pending: 1, processing: 0, error: 1 }, total_chunks: 321, total_bytes: 1 } };
      if (config.url === '/system/status') return { data: READY };
      return { data: { documents: [doc({ original_name: 'policy.pdf' })], total: 8 } };
    });
    expect(await screen.findByText('321 chunks indexed')).toBeInTheDocument();
    expect(screen.getByText('75% of documents')).toBeInTheDocument(); // 6 / 8, computed
    expect(screen.getByText('1 processing · 1 queued'.replace('1 processing', '0 processing'))).toBeInTheDocument();
    expect(screen.getByText('Needs attention')).toBeInTheDocument(); // errors = 1
    expect(await screen.findByText('System operational')).toBeInTheDocument();
    expect(screen.getByText('policy.pdf')).toBeInTheDocument();
    for (const fake of ['+12%', '98%', 'System Active']) expect(screen.queryByText(fake)).not.toBeInTheDocument();
  });

  it('reports degraded dependencies instead of claiming everything is fine', async () => {
    await renderDashboard((config) => {
      if (config.url === '/system/status') return { data: { ...READY, ready: false, checks: { database: 'ok', vector_store: 'failed' } } };
      if (config.url === '/documents/stats') return { data: { total: 0, by_status: {}, total_chunks: 0, total_bytes: 0 } };
      return { data: { documents: [], total: 0 } };
    });
    expect(await screen.findByText(/Degraded: vector store/)).toBeInTheDocument();
  });

  it('shows an error with a retry button when statistics cannot be loaded', async () => {
    let fail = true;
    const user = userEvent.setup();
    await renderDashboard((config) => {
      if (config.url === '/documents/stats') return fail ? 'network' : { data: { total: 3, by_status: { indexed: 3 }, total_chunks: 9, total_bytes: 1 } };
      if (config.url === '/system/status') return { data: READY };
      return { data: { documents: [], total: 0 } };
    });
    expect(await screen.findByRole('alert')).toHaveTextContent(/could not load statistics.*can't reach the server/i);
    fail = false;
    await user.click(screen.getByRole('button', { name: /try again/i }));
    expect(await screen.findByText('9 chunks indexed')).toBeInTheDocument();
  });

  it('warns when documents are queued but no worker is running', async () => {
    await renderDashboard((config) => {
      if (config.url === '/system/status') return { data: { ...READY, queue: { depth: 2, workers: 0 } } };
      if (config.url === '/documents/stats') return { data: { total: 2, by_status: { pending: 2 }, total_chunks: 0, total_bytes: 1 } };
      return { data: { documents: [], total: 0 } };
    });
    expect(await screen.findByText(/no indexing worker is running/i)).toBeInTheDocument();
  });

  it('says so when the status endpoint is unreachable', async () => {
    await renderDashboard((config) => (config.url === '/system/status' ? 'network' : config.url === '/documents/stats' ? { data: { total: 0, by_status: {}, total_chunks: 0, total_bytes: 0 } } : { data: { documents: [], total: 0 } }));
    expect(await screen.findByText('Status unavailable')).toBeInTheDocument();
  });
});

describe('Upload page', () => {
  async function renderUpload(handler: Parameters<typeof mockApi>[0]) {
    const mock = mockApi(handler);
    const { default: UploadPage } = await import('../pages/UploadPage');
    renderWithProviders(<UploadPage />);
    return mock;
  }
  const file = (name: string, size = 100, type = 'text/plain') => new File([new Uint8Array(size)], name, { type });

  it('is operable with the keyboard: the dropzone is a focusable button that opens the picker', async () => {
    await renderUpload(() => ({ data: {} }));
    const zone = screen.getByRole('button', { name: /upload documents/i });
    expect(zone).toHaveAttribute('tabindex', '0');
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    const click = vi.spyOn(input, 'click');
    zone.focus();
    await userEvent.keyboard('{Enter}');
    await userEvent.keyboard(' ');
    expect(click).toHaveBeenCalledTimes(2);
  });

  it('rejects unsupported or empty files immediately, without calling the server', async () => {
    const { calls } = await renderUpload(() => ({ data: {} }));
    const user = userEvent.setup({ applyAccept: false });
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, [file('virus.exe'), file('empty.txt', 0)]);
    expect(await screen.findByText(/unsupported file type/i)).toBeInTheDocument();
    expect(screen.getByText('The file is empty.')).toBeInTheDocument();
    expect(screen.getAllByText('Failed')).toHaveLength(2);
    expect(calls).toHaveLength(0);
    expect(screen.queryByRole('button', { name: /upload \d file/i })).not.toBeInTheDocument();
  });

  it('shows the server reason when an upload fails and keeps the other files going', async () => {
    let n = 0;
    await renderUpload(() => {
      n += 1;
      return n === 1 ? { status: 413, data: { detail: 'File exceeds the maximum size of 50 MB', code: 'payload_too_large' } } : { status: 202, data: { success: true, data: { document_id: 'd2', job_id: 'j2', filename: 'ok.txt', file_size: 5, status: 'pending' } } };
    });
    const user = userEvent.setup();
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, [file('big.txt'), file('ok.txt')]);
    await user.click(screen.getByRole('button', { name: /upload 2 files/i }));
    expect(await screen.findByText('File exceeds the maximum size of 50 MB')).toBeInTheDocument();
    expect(await screen.findByText('Uploaded. Indexing runs in the background.')).toBeInTheDocument();
  });

  it('follows an accepted document until it is indexed (no more eternal "Processing")', async () => {
    let polls = 0;
    await renderUpload((config) => {
      if (config.method === 'post') return { status: 202, data: { success: true, data: { document_id: 'd9', job_id: 'j9', filename: 'a.txt', file_size: 5, status: 'pending' } } };
      if (config.url?.startsWith('/documents/d9')) {
        polls += 1;
        return { data: doc({ document_id: 'd9', status: polls < 2 ? 'processing' : 'indexed', chunk_count: 7 }) };
      }
      return { data: { documents: [], total: 0 } };
    });
    const user = userEvent.setup();
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, [file('a.txt')]);
    await user.click(screen.getByRole('button', { name: /upload 1 file/i }));
    expect(await screen.findByText('Indexed successfully (7 chunks).', {}, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.getByText('Indexed')).toBeInTheDocument();
  });

  it('surfaces a permanent indexing failure with the reason', async () => {
    await renderUpload((config) => {
      if (config.method === 'post') return { status: 202, data: { success: true, data: { document_id: 'd5', job_id: 'j5', filename: 'a.txt', file_size: 5, status: 'pending' } } };
      if (config.url?.startsWith('/documents/d5')) return { data: doc({ document_id: 'd5', status: 'error', error_message: 'The PDF could not be read (it may be corrupt or encrypted).' }) };
      return { data: { documents: [], total: 0 } };
    });
    const user = userEvent.setup();
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, [file('a.txt')]);
    await user.click(screen.getByRole('button', { name: /upload 1 file/i }));
    expect(await screen.findByText(/could not be read.*corrupt/i, {}, { timeout: 3000 })).toBeInTheDocument();
  });

  it('remove buttons are labelled for screen readers', async () => {
    await renderUpload(() => ({ data: {} }));
    const user = userEvent.setup();
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, [file('notes.md')]);
    await user.click(screen.getByRole('button', { name: 'Remove notes.md' }));
    expect(screen.queryByText('notes.md')).not.toBeInTheDocument();
  });
});

describe('Document library', () => {
  async function renderLibrary(handler: Parameters<typeof mockApi>[0]) {
    const mock = mockApi(handler);
    const { default: DocumentLibrary } = await import('../pages/DocumentLibrary');
    renderWithProviders(<DocumentLibrary />);
    return mock;
  }
  const list = (docs = [doc()]) => ({ data: { documents: docs, total: docs.length } });

  it('deletes only after confirmation and tells the user', async () => {
    const { calls } = await renderLibrary((config) => (config.method === 'delete' ? { data: { deleted: true } } : list()));
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Delete handbook.pdf' }));
    const dialog = screen.getByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(calls.some((c) => c.method === 'delete')).toBe(false);

    await user.click(screen.getByRole('button', { name: 'Delete handbook.pdf' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete document' }));
    expect(await screen.findByText('Deleted “handbook.pdf”.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByRole('cell', { name: /handbook.pdf/ })).not.toBeInTheDocument();
  });

  it('explains a failed delete and keeps the document', async () => {
    await renderLibrary((config) => (config.method === 'delete' ? { status: 503, data: { detail: 'x', code: 'service_unavailable', request_id: 'rid-77' } } : list()));
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Delete handbook.pdf' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete document' }));
    const alerts = await screen.findAllByRole('alert');
    expect(alerts.some((a) => /could not delete.*rid-77/i.test(a.textContent ?? ''))).toBe(true);
    expect(screen.getByText('handbook.pdf')).toBeInTheDocument();
  });

  it('shows a load failure with retry instead of failing silently', async () => {
    let fail = true;
    await renderLibrary(() => (fail ? 'network' : list()));
    expect(await screen.findByRole('alert')).toHaveTextContent(/can't reach the server/i);
    fail = false;
    await userEvent.click(screen.getByRole('button', { name: /try again/i }));
    expect(await screen.findByText('handbook.pdf')).toBeInTheDocument();
  });

  it('hides destructive actions from non-admins and offers retry on failed documents to editors', async () => {
    signIn('editor');
    await renderLibrary(() => list([doc({ status: 'error', error_message: 'No extractable text' })]));
    expect(await screen.findByText('No extractable text')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Delete/ })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry indexing handbook.pdf' })).toBeInTheDocument();
  });

  it('is a labelled, semantic table with pressed-state filters and a labelled search box', async () => {
    await renderLibrary(() => list());
    await screen.findByText('handbook.pdf');
    expect(screen.getByRole('table', { name: /uploaded documents/i })).toBeInTheDocument();
    expect(screen.getAllByRole('columnheader')).toHaveLength(5);
    expect(screen.getByLabelText(/search documents/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'all' })).toHaveAttribute('aria-pressed', 'true');
    await userEvent.click(screen.getByRole('button', { name: 'error' }));
    expect(screen.getByRole('button', { name: 'error' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText('No documents found')).toBeInTheDocument();
  });

  it('keeps the list live while a document is still processing', async () => {
    let calls = 0;
    await renderLibrary(() => {
      calls += 1;
      return list([doc({ status: calls < 3 ? 'processing' : 'indexed' })]);
    });
    expect(await screen.findByText('Processing')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText('Indexed')).toBeInTheDocument(), { timeout: 3000 });
  });
});

describe('Chat page', () => {
  async function renderChat(streamImpl: (handlers: import('../services/chat').StreamHandlers) => void) {
    vi.resetModules();
    vi.doMock('../services/chat', async (importOriginal) => ({ ...(await importOriginal<typeof import('../services/chat')>()), streamChat: (_q: string, h: import('../services/chat').StreamHandlers) => { streamImpl(h); return vi.fn(); } }));
    const { default: ChatPage } = await import('../pages/ChatPage');
    renderWithProviders(<ChatPage />);
  }

  it('has a labelled input and announces the streaming answer politely', async () => {
    await renderChat((h) => {
      h.onToken('Employees get 25 days.');
      h.onCitation?.({ citation_id: 'c1', document_name: 'hr.pdf', page_number: 2, pages: [2, 3], score: 0.91, text: 'passage' });
      h.onDone();
    });
    const input = screen.getByLabelText('Ask a question about your documents');
    await userEvent.type(input, 'How many days?');
    await userEvent.click(screen.getByRole('button', { name: /ask/i }));
    const answer = await screen.findByText('Employees get 25 days.');
    expect(answer.closest('[aria-live]')).toHaveAttribute('aria-live', 'polite');
    const source = screen.getByRole('button', { name: /hr\.pdf/ });
    expect(source).toHaveTextContent('Pages 2–3'); // a passage spanning a page break shows the range
    expect(source).toHaveAttribute('aria-expanded', 'false');
    await userEvent.click(source);
    expect(screen.getByText(/passage/)).toBeInTheDocument();
  });

  it('shows a streaming failure, keeps the partial answer, and lets the user ask again', async () => {
    let attempt = 0;
    await renderChat((h) => {
      attempt += 1;
      if (attempt === 1) {
        h.onToken('Partial answ');
        h.onError(new ApiError({ kind: 'interrupted' }));
        h.onDone();
      } else {
        h.onToken('Complete answer.');
        h.onDone();
      }
    });
    await userEvent.type(screen.getByLabelText('Ask a question about your documents'), 'q1');
    await userEvent.click(screen.getByRole('button', { name: /ask/i }));
    expect(await screen.findByText('Partial answ')).toBeInTheDocument();
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent(/connection was interrupted/i);
    expect(screen.getByText(/response was cut off/i)).toBeInTheDocument();
    await userEvent.click(within(alert).getByRole('button', { name: /ask again/i }));
    expect(await screen.findByText('Complete answer.')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('shows rate-limit and permission failures in plain language', async () => {
    await renderChat((h) => {
      h.onError(new ApiError({ kind: 'http', status: 429, code: 'rate_limited', retryAfter: 12 }));
      h.onDone();
    });
    await userEvent.type(screen.getByLabelText('Ask a question about your documents'), 'hello');
    await userEvent.click(screen.getByRole('button', { name: /ask/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/too many requests.*12s/i);
  });

  it('offers a Stop button while generating', async () => {
    await renderChat(() => undefined); // never finishes
    await userEvent.type(screen.getByLabelText('Ask a question about your documents'), 'hello');
    await userEvent.click(screen.getByRole('button', { name: /ask/i }));
    expect(await screen.findByRole('button', { name: /stop generating/i })).toBeInTheDocument();
  });
});
