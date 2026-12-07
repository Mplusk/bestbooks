// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {InplaceContinuation} from './InplaceContinuation';

const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), {status, headers: {'Content-Type': 'application/json'}});
const available = {available: true, stage_index: 3, reason_code: 'ready', reason: 'Этапы подтверждены'};
const job = {id: 'task/1', kind: 'write', status: 'queued'};
afterEach(() => {cleanup(); sessionStorage.clear(); vi.unstubAllGlobals(); vi.restoreAllMocks();});

it('checks availability and continues the same task only after the user acts', async () => {
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => json(init?.method === 'POST' ? job : available));
  vi.stubGlobal('fetch', fetcher);
  const onQueued = vi.fn(); render(<InplaceContinuation runId="task/1" onQueued={onQueued} />);
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('Продолжение с сохранённого этапа'));
  fireEvent.click(await screen.findByRole('button', {name: 'Продолжить с этого этапа'}));
  await waitFor(() => expect(onQueued).toHaveBeenCalledOnce());
  expect(fetcher.mock.calls.map(call => call[0])).toEqual(['/api/v1/jobs/task%2F1/resume-here', '/api/v1/jobs/task%2F1/resume-here/3']);
  expect(new Headers(fetcher.mock.calls[1][1]?.headers).get('Idempotency-Key')).toMatch(/^[a-f0-9-]{36}$/i);
  expect(sessionStorage.length).toBe(0);
});

it('does not offer a continuation when the server disabled it', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json({available: false, stage_index: 3, reason_code: 'disabled', reason: 'Продолжение отключено'})));
  render(<InplaceContinuation runId="task/1" onQueued={vi.fn()} />);
  fireEvent.click(screen.getByText('Продолжение с сохранённого этапа'));
  expect(await screen.findByText('Продолжение отключено')).toBeTruthy();
  expect(screen.queryByRole('button', {name: 'Продолжить с этого этапа'})).toBeNull();
});

it('retries an uncertain response with the same key and original stage', async () => {
  let post = 0;
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method !== 'POST') return json(available);
    if (++post === 1) throw new Error('connection lost');
    return json(job);
  });
  vi.stubGlobal('fetch', fetcher);
  const onQueued = vi.fn(); render(<InplaceContinuation runId="task/1" onQueued={onQueued} />);
  fireEvent.click(screen.getByText('Продолжение с сохранённого этапа'));
  fireEvent.click(await screen.findByRole('button', {name: 'Продолжить с этого этапа'}));
  fireEvent.click(await screen.findByRole('button', {name: 'Проверить отправку с прежним ключом'}));
  await waitFor(() => expect(onQueued).toHaveBeenCalledOnce());
  const calls = fetcher.mock.calls.filter(call => call[1]?.method === 'POST');
  expect(calls.map(call => call[0])).toEqual(['/api/v1/jobs/task%2F1/resume-here/3', '/api/v1/jobs/task%2F1/resume-here/3']);
  expect(new Headers(calls[0][1]?.headers).get('Idempotency-Key')).toBe(new Headers(calls[1][1]?.headers).get('Idempotency-Key'));
});
