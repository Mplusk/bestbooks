// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { api } from './api';
import { RunsPage } from './workspace';

vi.mock('./api', async (original) => ({ ...(await original<typeof import('./api')>()), api: vi.fn() }));
vi.mock('./BookProgress', () => ({ BookProgress: () => null }));
vi.mock('./RunOverride', () => ({ RunOverride: () => null }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it.each([
  { current: 'rev', stale: false },
  { current: 'new-rev', stale: true },
])('pins a prepared comparison and blocks a changed revision ($current)', async ({ current, stale }) => {
  vi.mocked(api).mockImplementation(async (url) => {
    if (url === '/projects') return [{ id: 'p', title: 'Проект' }];
    if (url === '/projects/p/books') return [{ id: 'b', title: 'Книга' }];
    if (url === '/projects/p/books/b/scenes') return [{ id: 's', title: 'Сцена', revision_id: current, text: 'Тим дома.' }];
    if (url.startsWith('/jobs')) return { items: [] };
    return {};
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[{
    pathname: '/runs', search: '?project=p&book=b&scene=s&kind=compare',
    state: { comparisonDraft: { project: 'p', book: 'b', scene: 's', revision: 'rev', quote: 'Тим дома.', comment: 'Уточнить место' } },
  }]}><RunsPage /></MemoryRouter></QueryClientProvider>);
  await waitFor(() => expect((screen.getByLabelText('Точная цитата') as HTMLTextAreaElement).value).toBe('Тим дома.'));
  await waitFor(() => expect((screen.getByLabelText('Предлагаемая замена') as HTMLTextAreaElement).value).toBe('Тим дома.'));
  expect((screen.getByLabelText('Что должна исправить правка') as HTMLTextAreaElement).value).toBe('Уточнить место');
  await waitFor(() => expect(Boolean(screen.queryByText(/Версия сцены изменилась или ещё не загружена/))).toBe(stale));
  if (stale) expect((screen.getByRole('button', { name: 'Запустить' }) as HTMLButtonElement).disabled).toBe(true);
  expect(vi.mocked(api).mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false);
  client.clear();
});

it('submits the quoted revision and explicit replacement, without editing the scene', async () => {
  vi.mocked(api).mockImplementation(async (url, init) => {
    if (url === '/projects') return [{ id: 'p', title: 'Проект' }];
    if (url === '/projects/p/books') return [{ id: 'b', title: 'Книга' }];
    if (url === '/projects/p/books/b/scenes') return [{ id: 's', title: 'Сцена', revision_id: 'rev', text: 'Тим дома.' }];
    if (url === '/jobs' && init?.method === 'POST') return { id: 'new', project_id: 'p' };
    if (url.startsWith('/jobs')) return { items: [] };
    return {};
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[{
    pathname: '/runs', search: '?project=p&book=b&scene=s&kind=compare',
    state: { comparisonDraft: { project: 'p', book: 'b', scene: 's', revision: 'rev', quote: 'Тим дома.', comment: 'Уточнить место' } },
  }]}><RunsPage /></MemoryRouter></QueryClientProvider>);
  await waitFor(() => expect((screen.getByLabelText('Точная цитата') as HTMLTextAreaElement).value).toBe('Тим дома.'));
  await waitFor(() => expect((screen.getByRole('button', { name: 'Запустить' }) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.change(screen.getByLabelText('Предлагаемая замена'), { target: { value: 'Тим у дома.' } });
  fireEvent.click(screen.getByRole('button', { name: 'Запустить' }));
  await waitFor(() => expect(vi.mocked(api).mock.calls.some(([url, init]) => url === '/jobs' && init?.method === 'POST')).toBe(true));
  const posted = vi.mocked(api).mock.calls.find(([url, init]) => url === '/jobs' && init?.method === 'POST')!;
  expect(JSON.parse(String(posted[1]?.body)).comparison).toEqual({ expected_revision_id: 'rev', original: 'Тим дома.', replacement: 'Тим у дома.', goal: 'Уточнить место' });
  expect(vi.mocked(api).mock.calls.some(([url, init]) => url.includes('/scenes/') && ['PUT', 'PATCH'].includes(init?.method || ''))).toBe(false);
  client.clear();
});
