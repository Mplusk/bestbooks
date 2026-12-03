// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { Chapters } from './Chapters';

vi.mock('./BranchChapter', () => ({ BranchChapter: () => null }));
vi.mock('./ChapterQuality', () => ({ ChapterQuality: () => null }));
vi.mock('./RevisionPlans', () => ({ RevisionPlans: () => null }));
vi.mock('./ChapterDashboard', () => ({ ChapterDashboard: () => null }));
vi.mock('./SeriesDrift', () => ({ SeriesDrift: () => null }));
vi.mock('./TextSuggestions', () => ({ TextSuggestions: () => null }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

async function openChapter(count = 3) {
  const ids = Array.from({ length: count }, (_, i) => `s${i + 1}`);
  const fetcher = vi.fn(async (url: RequestInfo | URL, options?: RequestInit) => {
    const path = String(url);
    const result = options?.method === 'POST' ? { id: 'campaign' } : path.includes('/campaigns?') ? []
      : path.endsWith('/chapters') ? [{ id: 'c', title: 'Глава первая', scene_ids: ids }]
      : path.endsWith('/scenes') ? ids.map((id, i) => ({ id, title: `Сцена ${i + 1}` }))
      : path.endsWith('/books') ? [{ id: 'b', title: 'Книга' }] : [];
    return new Response(JSON.stringify(result), { headers: { 'Content-Type': 'application/json' } });
  });
  vi.stubGlobal('fetch', fetcher);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter initialEntries={['/projects/p/chapters']}><Routes><Route path="/projects/:id/chapters" element={<Chapters />} /></Routes></MemoryRouter>
  </QueryClientProvider>);
  await screen.findByRole('option', { name: 'Книга' });
  fireEvent.change(screen.getByLabelText('Книга'), { target: { value: 'b' } });
  fireEvent.click(await screen.findByRole('button', { name: /Глава первая/ }));
  return fetcher;
}

it('selects and clears all chapter scenes without starting work', async () => {
  const fetcher = await openChapter();
  fireEvent.click(screen.getByRole('button', { name: 'Выбрать все сцены главы' }));
  for (let i = 1; i <= 3; i++) expect((screen.getByRole('checkbox', { name: `Сцена ${i}` }) as HTMLInputElement).checked).toBe(true);
  expect((screen.getByRole('button', { name: 'Начать последовательную работу' }) as HTMLButtonElement).disabled).toBe(false);
  fireEvent.click(screen.getByRole('button', { name: 'Снять выбор' }));
  expect((screen.getByRole('button', { name: 'Начать последовательную работу' }) as HTMLButtonElement).disabled).toBe(true);
  expect(fetcher.mock.calls.every(([, options]) => options?.method !== 'POST')).toBe(true);
});

it('blocks gaps and submits a contiguous range in chapter order', async () => {
  const fetcher = await openChapter();
  fireEvent.click(screen.getByRole('checkbox', { name: 'Сцена 3' }));
  fireEvent.click(screen.getByRole('checkbox', { name: 'Сцена 1' }));
  expect(screen.getByRole('alert').textContent).toContain('непрерывный диапазон');
  expect((screen.getByRole('button', { name: 'Начать последовательную работу' }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole('checkbox', { name: 'Сцена 2' }));
  expect(screen.queryByRole('alert')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Начать последовательную работу' }));
  await waitFor(() => expect(fetcher.mock.calls.some(([url, opts]) => String(url).endsWith('/campaigns') && opts?.method === 'POST')).toBe(true));
  const call = fetcher.mock.calls.find(([url, opts]) => String(url).endsWith('/campaigns') && opts?.method === 'POST')!;
  expect(JSON.parse(String(call[1]?.body)).scene_ids).toEqual(['s1', 's2', 's3']);
});

it('does not offer bulk selection for a chapter above the 20 scene limit', async () => {
  await openChapter(21);
  expect((screen.getByRole('button', { name: 'Выбрать все сцены главы' }) as HTMLButtonElement).disabled).toBe(true);
});
