// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { BookProgress } from './BookProgress';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('shows actionable current scene states and book blockers', async () => {
  const fetcher = vi.fn(async (_url: RequestInfo | URL, _options?: RequestInit) => new Response(JSON.stringify({
    project_id: 'p', book_id: 'b', book_title: 'Книга', readiness: 'BLOCKED',
    blockers: ['Нужен аудит книги'], limitations: [], audit_current: false,
    scenes: [
      { scene_id: 'a', title: 'Письмо', revision_id: 'r', accepted_revision_id: null, column: 'action', reason: 'Нужна авторская проверка', run_id: 'run', run_status: 'unknown_remote_outcome' },
      { scene_id: 'b', title: 'Возвращение', revision_id: 'r2', accepted_revision_id: 'r2', column: 'ready', reason: 'Принята и проверена', run_id: null, run_status: null },
    ],
    chapters: [{ chapter_id: 'c', title: 'Первая глава', status: 'needs_check', reason: 'Оценка устарела' }],
  }), { headers: { 'Content-Type': 'application/json' } }));
  vi.stubGlobal('fetch', fetcher);
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><BookProgress projectId="p" bookId="b" /></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText('Книга ещё не готова к выпуску')).toBeTruthy();
  expect(screen.getByRole('progressbar').getAttribute('value')).toBe('1');
  expect(screen.getByRole('progressbar').getAttribute('max')).toBe('2');
  expect(screen.getByText('Что мешает выпуску (1)').closest('details')?.open).toBe(false);
  expect(screen.getByText('Нужен аудит книги')).toBeTruthy();
  expect(screen.getByText('Неизвестно, завершил ли провайдер запрос и был ли он тарифицирован.')).toBeTruthy();
  expect(screen.getByText('Письмо')).toBeTruthy();
  expect(screen.getAllByRole('link', {name:'Открыть сцену'})[0].getAttribute('href')).toBe('/projects/p/scenes/a');
  expect(screen.getByRole('link', {name:'Открыть задачу'}).getAttribute('href')).toBe('/runs?project=p&book=b&run=run#task-details');
  expect(screen.getByRole('link', {name:'Аудит и выпуск'}).getAttribute('href')).toBe('/projects/p?book=b#book-release');
  expect(fetcher.mock.calls.every(([, options]) => !options || !options.method || options.method === 'GET')).toBe(true);
  const filters = within(screen.getByRole('group', {name:'Фильтр этапов'}));
  fireEvent.click(filters.getByRole('button', {name:'Нужно внимание 1'}));
  expect(filters.getByRole('button', {name:'Нужно внимание 1'}).getAttribute('aria-pressed')).toBe('true');
  expect(screen.getByText('Письмо')).toBeTruthy();
  expect(screen.queryByText('Возвращение')).toBeNull();
  fireEvent.click(filters.getByRole('button', {name:'Все этапы'}));
  expect(screen.getByText('Возвращение')).toBeTruthy();
});

it('does not imply readiness when the status cannot be fetched', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 503 })));
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}><MemoryRouter><BookProgress projectId="p" bookId="b" /></MemoryRouter></QueryClientProvider>);
  await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('Не удалось загрузить'));
  expect(screen.queryByText('Проверки готовности пройдены')).toBeNull();
});

it('keeps the previous cards on failed refresh without keeping a readiness claim', async () => {
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json({
      book_title: 'Книга', readiness: 'READY', blockers: [], limitations: [], chapters: [],
      scenes: [{ scene_id: 'a', title: 'Письмо', column: 'ready' }],
    }))
    .mockResolvedValueOnce(new Response('{}', { status: 503 }));
  vi.stubGlobal('fetch', fetcher);
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><BookProgress projectId="p" bookId="b" /></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText('Проверки готовности пройдены')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', {name:'Обновить'}));
  expect((await screen.findByRole('alert')).textContent).toContain('последние полученные данные');
  expect(screen.getByText('Письмо')).toBeTruthy();
  expect(screen.queryByText('Проверки готовности пройдены')).toBeNull();
  fireEvent.click(screen.getByRole('button', {name:'Центр решений · сцен требуют внимания: 0 (последние данные)'}));
  expect(within(screen.getByRole('region', {name:'Центр решений'})).getByText(/Данные не обновились/)).toBeTruthy();
});

it('offers a clear decision overview without implying that problems were resolved', async () => {
  const fetcher = vi.fn(async () => Response.json({
    book_title: 'Книга', readiness: 'BLOCKED', blockers: [], limitations: [], chapters: [],
    scenes: [
      { scene_id: 'a', title: 'Письмо', column: 'action', reason: 'Проверить извлечённый факт', run_id: 'run', run_status: 'paused_review' },
      { scene_id: 'b', title: 'Дорога', column: 'action', reason: 'Неизвестен ответ', run_id: null, run_status: 'unknown_remote_outcome' },
      { scene_id: 'c', title: 'Финал', column: 'ready' },
    ],
  }));
  vi.stubGlobal('fetch', fetcher);
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><BookProgress projectId="p" bookId="b" /></MemoryRouter></QueryClientProvider>);
  const toggle = await screen.findByRole('button', {name:'Центр решений · сцен требуют внимания: 2'});
  expect(toggle.getAttribute('aria-expanded')).toBe('false');
  toggle.focus();
  expect(document.activeElement).toBe(toggle);
  fireEvent.click(toggle);
  expect(document.activeElement).toBe(toggle);
  const deck = within(screen.getByRole('region', {name:'Центр решений'}));
  expect(toggle.getAttribute('aria-expanded')).toBe('true');
  expect(toggle.getAttribute('aria-controls')).toBe('book-decision-center');
  expect(deck.getByText('Проверить извлечённый факт')).toBeTruthy();
  expect(deck.getByRole('link', {name:'Разобрать задачу'}).getAttribute('href')).toBe('/runs?project=p&book=b&run=run#task-details');
  expect(deck.getAllByRole('link', {name:'Открыть отчёты сцены'}).map(link => link.getAttribute('href'))).toEqual(['/projects/p/scenes/a', '/projects/p/scenes/b']);
  expect(deck.getByText(/Неизвестно, завершил ли провайдер запрос/)).toBeTruthy();
  expect(deck.queryByText('Финал')).toBeNull();
  expect(deck.queryByRole('button', {name:/Принять|Исправить/})).toBeNull();
  expect(fetcher.mock.calls).toHaveLength(2); // progress and the read-only triage overview
  fireEvent.click(toggle);
  expect(screen.queryByRole('region', {name:'Центр решений'})).toBeNull();
  expect(document.activeElement).toBe(toggle);
  expect(toggle.getAttribute('aria-controls')).toBeNull();
});

it('does not equate an empty decision overview with publication readiness', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    book_title: 'Книга', readiness: 'BLOCKED', blockers: [], limitations: [], chapters: [], scenes: [],
  })));
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><BookProgress projectId="p" bookId="b" /></MemoryRouter></QueryClientProvider>);
  fireEvent.click(await screen.findByRole('button', {name:'Центр решений · сцен требуют внимания: 0'}));
  expect(within(screen.getByRole('region', {name:'Центр решений'})).getByText(/Это не означает, что книга готова/)).toBeTruthy();
});
