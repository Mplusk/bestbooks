// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { SceneReports } from './SceneReports';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const report = { id: 'one', revision_id: 'r', status: 'INCONCLUSIVE', created_at: '2026-01-01',
  coverage: { kind: 'final_validation', not_run: ['ambiguous_or_unknown_entity', 'future_check'] },
  issues: [{ severity: 'major', category: 'CANON', description: 'Неясно, кто оставил письмо.', quote: 'Письмо у окна', suggestion: 'Уточните автора письма.' }] };
function show(rows: unknown[], onAccept = vi.fn()) {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(rows), { headers: { 'Content-Type': 'application/json' } })));
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <SceneReports projectId="p" sceneId="s" revisionId="r" onAccept={onAccept} disabled={false} />
  </QueryClientProvider>);
  return onAccept;
}
it('explains incomplete reports with evidence and does not allow acceptance', async () => {
  show([report]);
  fireEvent.click(await screen.findByText(/Проверка не завершена · Текущая версия/));
  expect(screen.getByText('Нужно уточнить, к каким карточкам мира относятся упоминания.')).toBeTruthy();
  expect(screen.getByText('Требуется дополнительная проверка: future_check')).toBeTruthy();
  expect(screen.getByText(/Существенное замечание/)).toBeTruthy();
  expect(screen.getByText('«Письмо у окна»')).toBeTruthy();
  expect(screen.getByText('Предложение: Уточните автора письма.')).toBeTruthy();
  expect(screen.getByText(/После изменений или разбора фактов запустите проверку заново/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: /Принять сцену/ })).toBeNull();
});
it('offers acceptance only for a current passing final report', async () => {
  const accept = show([{ ...report, id: 'old', revision_id: 'old', status: 'PASS', coverage: { kind: 'final_validation', not_run: [] }, issues: [] },
    { ...report, id: 'current', status: 'PASS', coverage: { kind: 'final_validation', not_run: [] }, issues: [] }]);
  const summaries = await screen.findAllByText(/Проверка пройдена/);
  fireEvent.click(summaries[0]); fireEvent.click(summaries[1]);
  expect(screen.getByText(/Этот отчёт относится к другой версии/)).toBeTruthy();
  const current = summaries[1].parentElement!;
  fireEvent.click(within(current).getByRole('button', { name: 'Принять сцену по этому отчёту' }));
  expect(accept).toHaveBeenCalledOnce();
  expect(accept.mock.calls[0][0].id).toBe('current');
});
it('requires reviewing soft warnings before accepting that exact report', async () => {
  const accept = show([{ ...report, status:'PASS', coverage:{ kind:'final_validation', not_run:[],
    triage:{version:'triage-v1', soft_warnings:[{severity:'minor', description:'Спорный ритм', quote:'Письмо у окна'}]} },
    issues:[{severity:'minor', description:'Спорный ритм', quote:'Письмо у окна'}] }]);
  fireEvent.click(await screen.findByText(/Проверка пройдена · Текущая версия/));
  const button = screen.getByRole('button', {name:'Принять сцену по этому отчёту'}) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  fireEvent.click(screen.getByRole('checkbox', {name:/Я рассмотрел предупреждения этого отчёта/}));
  expect(button.disabled).toBe(false);
  fireEvent.click(button);
  expect(accept.mock.calls[0][1]).toBe(true);
});
it('labels a scoped intention pass without presenting scene acceptance', async () => {
  show([{ ...report, status: 'PASS', coverage: { kind: 'omission_acceptance_v1', not_run: [] }, issues: [] }]);
  fireEvent.click(await screen.findByText(/Проверены отдельные намерения · Текущая версия/));
  expect(screen.getByText(/Этот отчёт не подтверждает готовность сцены или книги/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: /Принять сцену/ })).toBeNull();
});
it('explains a source-backed omission and blocks scene acceptance', async () => {
  show([{ ...report, status: 'FAIL', coverage: { kind: 'final_validation', not_run: ['style_reviewer_extraction_span_coverage'] },
    issues: [{ severity: 'major', category: 'EXTRACTION_OMISSION', description: 'Потеряно перемещение ключа.',
      quote: 'Лиса спрятала ключ.', evidence_status: 'verified_quote', suggestion: 'Зафиксировать новое место ключа.' }] }]);
  fireEvent.click(await screen.findByText(/Есть существенные замечания · Текущая версия/));
  expect(screen.getByText(/Пропущенное событие/)).toBeTruthy();
  expect(screen.getByText('«Лиса спрятала ключ.»')).toBeTruthy();
  expect(screen.getByText('Проверка цитаты: Цитата подтверждена в тексте')).toBeTruthy();
  expect(screen.getByText('Проверяющий стиль не подтвердил полноту каждого фрагмента подходящими фактами и цитатами.')).toBeTruthy();
  expect(screen.queryByRole('button', { name: /Принять сцену/ })).toBeNull();
});

it('explains missing story event checks without offering scene acceptance', async () => {
  show([{ ...report, coverage: { kind: 'final_validation', not_run: ['story_event_scope', 'story_event_actor_status'] }, issues: [] }]);
  fireEvent.click(await screen.findByText(/Проверка не завершена · Текущая версия/));
  expect(screen.getByText('Не удалось подтвердить участников или условия проверки сюжетного события.')).toBeTruthy();
  expect(screen.getByText('Не удалось подтвердить состояние участника в момент сюжетного события.')).toBeTruthy();
  expect(screen.queryByRole('button', { name: /Принять сцену/ })).toBeNull();
});
