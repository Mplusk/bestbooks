// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BookQuality } from './BookQuality';

const base = '/projects/p/books/b';
const scene = {scene_id:'s', title:'Начало', revision_id:'v', total:99, blockers:[]};
const ready = {
  status:'READY', blockers:[], scenes:[scene], limitations:['Нужна авторская вычитка'],
  book_audit_id:'audit', series_audit_id:'audit', fingerprint:'a'.repeat(64),
};
function show(report: object) {
  const fetcher = vi.fn().mockResolvedValueOnce(Response.json(report));
  vi.stubGlobal('fetch', fetcher);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <BookQuality base={base} bookId="b" />
    </QueryClientProvider>,
  );
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('Показать сводку'));
  return fetcher;
}
describe('book quality snapshot', () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
  it('shows limitations and removes an earlier result when refresh fails', async () => {
    const fetcher = show(ready);
    expect(await screen.findByText('Литературные критерии выполнены')).toBeTruthy();
    expect(screen.getByText(/100 означает, что вычетов нет/)).toBeTruthy();
    expect(screen.getByText('Нужна авторская вычитка')).toBeTruthy();
    expect(fetcher.mock.calls[0][0]).toBe('/api/v1' + base + '/lqe/publication');
    fetcher.mockRejectedValueOnce(new Error('offline'));
    fireEvent.click(screen.getByText('Обновить сводку'));
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.queryByText('Литературные критерии выполнены')).toBeNull();
    expect(screen.queryByText('Скачать JSON')).toBeNull();
  });
  it('keeps high-scoring scenes blocked when the series audit is missing', async () => {
    show({...ready, status:'BLOCKED', blockers:['Нет аудита серии']});
    expect(await screen.findByText('Нет аудита серии')).toBeTruthy();
    expect(screen.getByText('Литературная готовность не подтверждена')).toBeTruthy();
    expect((screen.getByText('Подготовить выпуск к публикации') as HTMLButtonElement).disabled).toBe(true);
  });
  it('pins preparation to the displayed checks', async () => {
    const fetcher = show(ready);
    fetcher.mockResolvedValueOnce(Response.json({release_id:'release'}));
    fireEvent.click(await screen.findByText('Подготовить выпуск к публикации'));
    expect(await screen.findByText(/Подготовлен выпуск release/)).toBeTruthy();
    expect(fetcher.mock.calls[1][0]).toBe('/api/v1' + base + '/lqe/publication/prepare');
    expect(JSON.parse(fetcher.mock.calls[1][1].body)).toEqual({fingerprint:ready.fingerprint});
  });
  it.each([{scenes:[]}, {book_audit_id:null}, {series_audit_id:null}, {scenes:[{...scene,total:null}]}])(
    'does not announce readiness for incomplete data', async missing => {
      show({...ready,...missing});
      expect(await screen.findByText('Литературная готовность не подтверждена')).toBeTruthy();
    },
  );
});
