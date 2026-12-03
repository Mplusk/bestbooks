// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { SeriesPlanning } from './SeriesPlanning';

vi.mock('./TextSuggestions', () => ({ TextSuggestions: () => null }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
function show() {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter><SeriesPlanning projectId="p" /></MemoryRouter>
  </QueryClientProvider>);
}
it('links each planning result to the corresponding task without starting a request', async () => {
  const fetcher = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => new Response(JSON.stringify({ items: [
    { id: 'one', kind: 'concept', status: 'succeeded' }, { id: 'two', kind: 'outline', status: 'paused_review' },
  ] }), { headers: { 'Content-Type': 'application/json' } }));
  vi.stubGlobal('fetch', fetcher);
  show();
  const links = await screen.findAllByRole('link', { name: /Открыть задачу и результат/ });
  expect(links.map((link) => link.getAttribute('href'))).toEqual([
    '/runs?project=p&run=one#task-details', '/runs?project=p&run=two#task-details',
  ]);
  expect(fetcher.mock.calls.every(([, options]) => options?.method !== 'POST')).toBe(true);
});

it('announces a failed submission as an error and does not report success', async () => {
  vi.stubGlobal('fetch', vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => init?.method === 'POST'
    ? new Response(JSON.stringify({ detail: 'Модель недоступна' }), { status: 503 })
    : new Response(JSON.stringify({ items: [] }), { headers: { 'Content-Type': 'application/json' } })));
  show();
  await screen.findByText('Задач планирования пока нет.');
  fireEvent.click(screen.getByRole('button', { name: 'Подготовить предложение' }));
  expect((await screen.findByRole('alert')).textContent).toContain('Модель недоступна');
  expect(screen.queryByText(/Задание добавлено/)).toBeNull();
});
