// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { CorrectionIssueHistory } from './CorrectionIssueHistory';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
function show(response: Response, id = 'job/id') {
  const fetcher = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => response);
  vi.stubGlobal('fetch', fetcher);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <CorrectionIssueHistory jobId={id} />
  </QueryClientProvider>);
  return fetcher;
}
const payload = { scope: 'exact_omission_source', items: [{ id:'i',
  source: { quote:'Тим сказал:\n«Я иду».', revision_id:'revision-1' },
  runs: [{id:'run-1', status:'succeeded'}, {id:'run-2', status:'paused_review'}],
}] };

it('shows exact evidence and separate recorded run statuses with a GET request', async () => {
  const fetcher = show(Response.json(payload));
  const quote = await screen.findByText(/Тим сказал/);
  expect(quote.textContent).toBe('Тим сказал:\n«Я иду».');
  expect(quote.style.whiteSpace).toBe('pre-wrap');
  expect(screen.getByText('Версия сцены: revision-1')).toBeTruthy();
  expect(screen.getByText('Завершена · run-1')).toBeTruthy();
  expect(screen.getByText('Ожидает проверки · run-2')).toBeTruthy();
  expect(screen.getByText(/Статусы запусков не означают исправление, согласие моделей или изменение канона/)).toBeTruthy();
  expect(fetcher.mock.calls[0][0]).toBe('/api/v1/jobs/job%2Fid/issues');
  expect(fetcher.mock.calls[0][1]?.method ?? 'GET').toBe('GET');
  expect(screen.queryByRole('button', {name:/Принять|Исправить|Повторить задачу/})).toBeNull();
});

it.each([
  [404, 'Сведения недоступны: задача или адрес для получения связей не найдены.'],
  [409, 'Не удалось подтвердить сохранённые связи. Не используйте их как доказательство.'],
  [503, 'Не удалось загрузить связанные пропуски.'],
])('does not present data as verified when the endpoint returns %s', async (status, message) => {
  show(Response.json({detail:'error'}, {status}));
  expect((await screen.findByRole('alert')).textContent).toContain(message);
  expect(screen.getByRole('button', {name:'Повторить загрузку'})).toBeTruthy();
  expect(screen.queryByText(/Версия сцены:/)).toBeNull();
});

it('does not assume that an empty lineage proves the absence of omissions', async () => {
  show(Response.json({scope:'exact_omission_source', items:[]}));
  expect(await screen.findByText(/Это не означает, что другие пропуски отсутствуют/)).toBeTruthy();
});

it('does not show malformed records or treat an unrecognised scope as evidence', async () => {
  show(Response.json({scope:'exact_omission_source', items:[...payload.items, {id:'broken', source:{quote:'без версии'}}]}));
  expect((await screen.findByRole('alert')).textContent).toContain('Часть записей');
  expect(screen.queryByText('без версии')).toBeNull();
  cleanup(); vi.unstubAllGlobals();
  show(Response.json({scope:'other', items:payload.items}));
  expect((await screen.findByRole('alert')).textContent).toContain('неподдерживаемые данные');
  expect(screen.queryByText(/Тим сказал/)).toBeNull();
});
