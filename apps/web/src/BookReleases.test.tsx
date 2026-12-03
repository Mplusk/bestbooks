// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BookReleases } from './BookReleases';

vi.mock('./BookQuality', () => ({ BookQuality: () => null }));
vi.mock('./Originality', () => ({ Originality: () => null }));
vi.mock('./LiteraryHistory', () => ({ LiteraryHistory: () => null }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('explains audit findings and limits while preserving the original report and release rules', async () => {
  const audits = [
    { id: 'a', status: 'FAIL', error: null, created_at: '2026-01-01', primary_status: 'PASS', verification_status: 'FAIL', verification_report: { summary: 'Вторая модель нашла расхождение.' }, report: {
      summary: 'Есть противоречие.', chapter_coverage: { status: 'FAIL', reason: 'Порядок событий различается.' },
      findings: [{ severity: 'major', description: 'Письмо потеряно.', quote: 'Письмо лежало у окна.', suggestion: 'Уточните место.' }],
      limitations: ['Проверка не гарантирует отсутствия ошибок.'],
    } },
    { id: 'b', status: 'PASS', error: null, created_at: '2026-01-01', report: { summary: 'Противоречий не найдено.' } },
    { id: 'c', status: 'unknown_remote_outcome', error: null, created_at: '2026-01-01', report: null },
  ];
  const fetcher = vi.fn(async (url: RequestInfo | URL, _options?: RequestInit) => new Response(JSON.stringify(String(url).endsWith('/audits') ? audits : []), { headers: { 'Content-Type': 'application/json' } }));
  vi.stubGlobal('fetch', fetcher);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <BookReleases projectId="p" bookId="b" />
  </QueryClientProvider>);
  const failed = (await screen.findByText('Есть противоречие.')).parentElement!;
  expect(within(failed).getByText('Есть противоречие.')).toBeTruthy();
  expect(within(failed).getByText('Проверка глав: Есть существенные замечания · Порядок событий различается.')).toBeTruthy();
  expect(within(failed).getByText('«Письмо лежало у окна.»')).toBeTruthy();
  expect(within(failed).getByText('Проверка не гарантирует отсутствия ошибок.')).toBeTruthy();
  expect(within(failed).getByText('Полные технические данные аудита')).toBeTruthy();
  expect(within(failed).getByText(/Первая оценка: Аудит пройден/)).toBeTruthy();
  fireEvent.click(within(failed).getByText('Отчёт второй модели'));
  expect(within(failed).getByText('Вторая модель нашла расхождение.')).toBeTruthy();
  expect(within(failed).queryByRole('button', { name: /Зафиксировать/ })).toBeNull();
  expect(screen.getAllByRole('button', { name: 'Зафиксировать архивный выпуск' })).toHaveLength(1);
  expect(screen.getByText(/Неизвестно, завершился ли запрос и был ли он тарифицирован/)).toBeTruthy();
  expect(fetcher.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true);
});
