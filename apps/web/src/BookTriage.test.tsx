// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { BookTriage } from './BookTriage';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const report = {project_id:'p', book_id:'b', context_freshness:'not_checked', complete:false,
  limitations:['Актуальность канона не проверена.'], next_after:'s2', scenes:[
    {scene_id:'s1', title:'Письмо', revision_id:'r1', report_id:'v1', run_id:'j1', report_state:'saved_snapshot_consistent', items_truncated:true,
      items:[{level:'hard', source:'missing_check', code:'story_event_scope', description:'Не хватает проверки', quote:'Цитата', quote_state:'exact_unique', quote_truncated:true}]},
    {scene_id:'s2', title:'Дорога', revision_id:'r2', run_id:null, report_state:'scene_changed_during_read', items:[], items_truncated:false},
  ]};
function show(fetcher: ReturnType<typeof vi.fn>) {
  vi.stubGlobal('fetch', fetcher);
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}>
    <MemoryRouter><BookTriage projectId="p" bookId="b" /></MemoryRouter>
  </QueryClientProvider>);
}
it('shows bounded saved findings with scope and quotation limitations', async () => {
  const fetcher = vi.fn(async () => Response.json(report)); show(fetcher);
  expect(await screen.findByText('Не хватает проверки')).toBeTruthy();
  expect(screen.getByText('Актуальность канона не проверена.')).toBeTruthy();
  expect(screen.getByText('Источник в отчёте: missing_check')).toBeTruthy();
  expect(screen.getByText('Код причины: story_event_scope')).toBeTruthy();
  expect(screen.getByText(/Это неполный обзор, а не публикационный допуск/)).toBeTruthy();
  expect(screen.getByText(/Полная цитата найдена.*Показана только часть цитаты/)).toBeTruthy();
  expect(screen.getByText(/Показана только часть замечаний этой сцены/)).toBeTruthy();
  expect(screen.getByText(/Сцена изменилась во время загрузки/)).toBeTruthy();
  expect(screen.getByRole('link', {name:'Открыть задачу с отчётом'}).getAttribute('href')).toBe('/runs?project=p&book=b&run=j1#task-details');
  expect(screen.queryByRole('button', {name:/Принять|Исправить/})).toBeNull();
});
it('navigates pages using returned cursor and shows unverified reports safely', async () => {
  const fetcher = vi.fn(async (url: RequestInfo | URL) => String(url).includes('after=s2')
    ? Response.json({...report, next_after:null, scenes:[{scene_id:'s3', title:'Конец', revision_id:'r3', run_id:null, report_state:'missing_or_unverified', items:[], items_truncated:false}]})
    : Response.json(report));
  show(fetcher);
  fireEvent.click(await screen.findByRole('button', {name:'Следующая страница замечаний'}));
  expect(await screen.findByText(/Отчёт для сохранённой версии не найден/)).toBeTruthy();
  expect(screen.queryByText('Не хватает проверки')).toBeNull();
  expect(fetcher.mock.calls.some(([url]) => String(url).includes('after=s2'))).toBe(true);
  fireEvent.click(screen.getByRole('button', {name:'Предыдущая страница замечаний'}));
  expect(await screen.findByText('Не хватает проверки')).toBeTruthy();
});
it('does not present a network error or another book as a verified result', async () => {
  show(vi.fn(async () => new Response('{}', {status:503})));
  expect((await screen.findByRole('alert')).textContent).toContain('Их наличие и актуальность неизвестны');
  cleanup(); vi.unstubAllGlobals();
  show(vi.fn(async () => Response.json({...report, book_id:'other'})));
  expect((await screen.findByRole('alert')).textContent).toContain('неподдерживаемые данные');
  expect(screen.queryByText('Не хватает проверки')).toBeNull();
});
it('rejects malformed scene data instead of treating it as an empty report', async () => {
  show(vi.fn(async () => Response.json({...report, scenes:[null]})));
  expect((await screen.findByRole('alert')).textContent).toContain('неподдерживаемые данные');
  expect(screen.queryByText(/В этом отчёте нет показанных замечаний/)).toBeNull();
});
it('rejects non-string descriptions and codes without rendering them as React children', async () => {
  show(vi.fn(async () => Response.json({...report, scenes:[{...report.scenes[0],
    items:[{...report.scenes[0].items[0], description:{unexpected:'object'}}]}]})));
  expect((await screen.findByRole('alert')).textContent).toContain('неподдерживаемые данные');
  expect(screen.queryByText('Цитата')).toBeNull();
});
it('does not present an unverified quotation as exact', async () => {
  show(vi.fn(async () => Response.json({...report, scenes:[{...report.scenes[0], items_truncated:false,
    items:[{level:'soft', source:'issue', code:null, description:'Спорный ритм', quote:'Фрагмент', quote_state:'unverified', quote_truncated:false}]}]})));
  const panel = within(await screen.findByRole('region', {name:'Сохранённые замечания книги'}));
  expect(await panel.findByText('Точное совпадение цитаты не подтверждено.')).toBeTruthy();
  expect(panel.queryByText(/Полная цитата найдена/)).toBeNull();
});
it('keeps focus and allows returning when the next page fails', async () => {
  show(vi.fn(async (url: RequestInfo | URL) => String(url).includes('after=s2')
    ? new Response('{}', {status:503}) : Response.json(report)));
  const next = await screen.findByRole('button', {name:'Следующая страница замечаний'});
  next.focus();
  fireEvent.click(next);
  expect(document.activeElement).toBe(screen.getByRole('heading', {name:'Сохранённые замечания'}));
  expect((await screen.findByRole('alert')).textContent).toContain('Их наличие и актуальность неизвестны');
  fireEvent.click(screen.getByRole('button', {name:'Предыдущая страница замечаний'}));
  expect(await screen.findByText('Не хватает проверки')).toBeTruthy();
});
it('hides cached data while a page is being refreshed', async () => {
  let firstPageCalls = 0;
  let complete: ((value: Response) => void) | undefined;
  show(vi.fn(async (url: RequestInfo | URL) => {
    if (String(url).includes('after=s2')) return Response.json({...report, next_after:null, scenes:[]});
    if (++firstPageCalls === 1) return Response.json(report);
    return new Promise<Response>(resolve => { complete = resolve; });
  }));
  fireEvent.click(await screen.findByRole('button', {name:'Следующая страница замечаний'}));
  fireEvent.click(await screen.findByRole('button', {name:'Предыдущая страница замечаний'}));
  expect(screen.getByRole('status').textContent).toContain('Загружаем');
  expect(screen.queryByText('Не хватает проверки')).toBeNull();
  complete!(Response.json(report));
  expect(await screen.findByText('Не хватает проверки')).toBeTruthy();
});
it('refreshes current page only after an explicit request', async () => {
  const fetcher = vi.fn(async () => Response.json(report));
  show(fetcher);
  const refresh = await screen.findByRole('button', {name:'Обновить замечания'});
  fireEvent.click(refresh);
  expect(document.activeElement).toBe(screen.getByRole('heading', {name:'Сохранённые замечания'}));
  expect(await screen.findByText('Не хватает проверки')).toBeTruthy();
  expect(fetcher).toHaveBeenCalledTimes(2);
});
