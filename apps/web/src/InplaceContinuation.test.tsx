// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest';
import {act, cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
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

it('continues a review only when the server returns the same review task', async () => {
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => json(init?.method === 'POST'
    ? {...job, kind: 'review'} : {...available, stage_index: 2}));
  vi.stubGlobal('fetch', fetcher);
  const onQueued = vi.fn(); render(<InplaceContinuation runId="task/1" kind="review" onQueued={onQueued} />);
  fireEvent.click(screen.getByText('Продолжение с сохранённого этапа'));
  fireEvent.click(await screen.findByRole('button', {name: 'Продолжить с этого этапа'}));
  await waitFor(() => expect(onQueued).toHaveBeenCalledOnce());
  expect(fetcher.mock.calls[1][0]).toBe('/api/v1/jobs/task%2F1/resume-here/2');
});

it('does not confirm a review continuation if the server responds with a write task', async () => {
  vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => json(init?.method === 'POST' ? job : available)));
  const onQueued = vi.fn(); render(<InplaceContinuation runId="task/1" kind="review" onQueued={onQueued} />);
  fireEvent.click(screen.getByText('Продолжение с сохранённого этапа'));
  fireEvent.click(await screen.findByRole('button', {name: 'Продолжить с этого этапа'}));
  expect((await screen.findByRole('alert')).textContent).toContain('не подтверждён');
  expect(onQueued).not.toHaveBeenCalled();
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

it('recovers the original request after reload even when the current stage has changed', async () => {
  const key = 'b01f45a5-d454-47e3-ab09-d8f84f23f10a';
  sessionStorage.setItem('bookfactory.inplace-resume.v1:task/1', JSON.stringify({key, stage: 3}));
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => init?.method === 'POST' ? json(job)
    : json({available: false, stage_index: 5, reason_code: 'not_paused', reason: 'Задача продолжилась'}));
  vi.stubGlobal('fetch', fetcher);
  const onQueued = vi.fn(); render(<InplaceContinuation runId="task/1" onQueued={onQueued} />);
  fireEvent.click(screen.getByText('Продолжение с сохранённого этапа'));
  fireEvent.click(await screen.findByRole('button', {name: 'Проверить отправку с прежним ключом'}));
  await waitFor(() => expect(onQueued).toHaveBeenCalledOnce());
  expect(fetcher.mock.calls[1][0]).toBe('/api/v1/jobs/task%2F1/resume-here/3');
  expect(new Headers(fetcher.mock.calls[1][1]?.headers).get('Idempotency-Key')).toBe(key);
});

it.each([408, 429])('keeps the original request after an uncertain HTTP %s and a later conflict', async status => {
  const key = 'b01f45a5-d454-47e3-ab09-d8f84f23f10a';
  vi.spyOn(crypto, 'randomUUID').mockReturnValue(key);
  let posts = 0;
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method !== 'POST') return json(available);
    posts++;
    return posts === 1 ? json({detail: 'Неизвестный исход'}, status)
      : posts === 2 ? json({detail: 'Пока занято'}, 409) : json(job);
  });
  vi.stubGlobal('fetch', fetcher);
  const onQueued = vi.fn(); render(<InplaceContinuation runId="task/1" onQueued={onQueued} />);
  fireEvent.click(screen.getByText('Продолжение с сохранённого этапа'));
  fireEvent.click(await screen.findByRole('button', {name: 'Продолжить с этого этапа'}));
  fireEvent.click(await screen.findByRole('button', {name: 'Проверить отправку с прежним ключом'}));
  expect((await screen.findByRole('alert')).textContent).toContain('Пока занято');
  fireEvent.click(screen.getByRole('button', {name: 'Проверить отправку с прежним ключом'}));
  await waitFor(() => expect(onQueued).toHaveBeenCalledOnce());
  const calls = fetcher.mock.calls.filter(call => call[1]?.method === 'POST');
  expect(calls.map(call => new Headers(call[1]?.headers).get('Idempotency-Key'))).toEqual([key, key, key]);
});

it.each([0, 3])('allows recovery of stage %i with the saved key when availability is down', async (stage) => {
  const key = 'b01f45a5-d454-47e3-ab09-d8f84f23f10a';
  sessionStorage.setItem('bookfactory.inplace-resume.v1:task/1', JSON.stringify({key, stage}));
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => init?.method === 'POST' ? json(job)
    : json({detail: 'unavailable'}, 503));
  vi.stubGlobal('fetch', fetcher);
  const onQueued = vi.fn(); render(<InplaceContinuation runId="task/1" onQueued={onQueued} />);
  fireEvent.click(screen.getByText('Продолжение с сохранённого этапа'));
  await screen.findByRole('alert');
  fireEvent.click(screen.getByRole('button', {name: 'Проверить отправку с прежним ключом'}));
  await waitFor(() => expect(onQueued).toHaveBeenCalledOnce());
  expect(fetcher.mock.calls[1][0]).toBe('/api/v1/jobs/task%2F1/resume-here/' + stage);
  expect(new Headers(fetcher.mock.calls[1][1]?.headers).get('Idempotency-Key')).toBe(key);
});

it('keeps an in-flight request tied to its original task if the component changes task', async () => {
  let resolvePost: (response: Response) => void = () => {};
  const pending = new Promise<Response>(resolve => {resolvePost = resolve;});
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => init?.method === 'POST' ? pending : json(available));
  vi.stubGlobal('fetch', fetcher);
  const onQueued = vi.fn();
  const view = render(<InplaceContinuation runId="task/1" onQueued={onQueued} />);
  fireEvent.click(screen.getByText('Продолжение с сохранённого этапа'));
  fireEvent.click(await screen.findByRole('button', {name: 'Продолжить с этого этапа'}));
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  const original = sessionStorage.getItem('bookfactory.inplace-resume.v1:task/1');
  expect(original).toBeTruthy();
  view.rerender(<InplaceContinuation runId="task/2" onQueued={onQueued} />);
  await act(async () => {resolvePost(json(job)); await pending;});
  expect(sessionStorage.getItem('bookfactory.inplace-resume.v1:task/1')).toBe(original);
  expect(sessionStorage.getItem('bookfactory.inplace-resume.v1:task/2')).toBeNull();
  expect(onQueued).not.toHaveBeenCalled();
});
