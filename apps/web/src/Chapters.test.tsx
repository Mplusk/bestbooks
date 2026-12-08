// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { Chapters } from './Chapters';

vi.mock('./BranchChapter', () => ({ BranchChapter: ({ onBranch }: { onBranch: (value: string) => void }) => <>
  <button onClick={() => onBranch('branch')}>Выбрать рабочую ветку</button>
  <button onClick={() => onBranch('')}>Основная ветка</button>
</> }));
vi.mock('./ChapterQuality', () => ({ ChapterQuality: () => null }));
vi.mock('./RevisionPlans', () => ({ RevisionPlans: () => null }));
vi.mock('./ChapterDashboard', () => ({ ChapterDashboard: () => null }));
vi.mock('./SeriesDrift', () => ({ SeriesDrift: () => null }));
vi.mock('./TextSuggestions', () => ({ TextSuggestions: () => null }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

async function openChapter(count = 3, campaignRows: unknown[] = []) {
  const ids = Array.from({ length: count }, (_, i) => `s${i + 1}`);
  const fetcher = vi.fn(async (url: RequestInfo | URL, options?: RequestInit) => {
    const path = String(url);
    const result = options?.method === 'POST' ? { id: 'campaign' } : path.includes('/campaigns?') ? campaignRows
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
  const body = JSON.parse(String(call[1]?.body));
  expect(body.scene_ids).toEqual(['s1', 's2', 's3']);
  expect(body.workflow_mode).toBe('guided');
});

it('allows semi-automatic work only on a working branch and resets when leaving it', async () => {
  const fetcher = await openChapter();
  const mode = screen.getByLabelText('Режим работы') as HTMLSelectElement;
  expect(mode.value).toBe('guided');
  expect((screen.getByRole('option', {name: /Полуавтоматический — рабочая ветка/}) as HTMLOptionElement).disabled).toBe(true);
  expect((screen.getByRole('option', {name: /Пакетный черновик — рабочая ветка/}) as HTMLOptionElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole('button', {name: 'Выбрать рабочую ветку'}));
  expect((screen.getByRole('option', {name: /Полуавтоматический — рабочая ветка/}) as HTMLOptionElement).disabled).toBe(false);
  fireEvent.change(mode, {target: {value: 'semi_auto'}});
  expect(screen.getByText(/При неопределённости кампания остановится/)).toBeTruthy();
  fireEvent.click(screen.getByRole('checkbox', {name: 'Сцена 1'}));
  fireEvent.click(screen.getByRole('button', {name: 'Начать последовательную работу'}));
  await waitFor(() => expect(fetcher.mock.calls.some(([url, opts]) => String(url).endsWith('/campaigns') && opts?.method === 'POST')).toBe(true));
  const call = fetcher.mock.calls.find(([url, opts]) => String(url).endsWith('/campaigns') && opts?.method === 'POST')!;
  expect(JSON.parse(String(call[1]?.body))).toMatchObject({branch_id: 'branch', workflow_mode: 'semi_auto'});
  fireEvent.click(screen.getByRole('button', {name: 'Основная ветка'}));
  expect(mode.value).toBe('guided');
});

it('offers batch drafts only for a working branch and explains their limits', async () => {
  const fetcher = await openChapter();
  const mode = screen.getByLabelText('Режим работы') as HTMLSelectElement;
  fireEvent.click(screen.getByRole('button', {name: 'Выбрать рабочую ветку'}));
  expect((screen.getByRole('option', {name: /Пакетный черновик — рабочая ветка/}) as HTMLOptionElement).disabled).toBe(false);
  fireEvent.change(screen.getByLabelText('Задача'), {target: {value: 'review'}});
  fireEvent.change(mode, {target: {value: 'batch_draft'}});
  expect((screen.getByLabelText('Задача') as HTMLSelectElement).value).toBe('write');
  expect((screen.getByRole('option', {name: 'Проверить'}) as HTMLOptionElement).disabled).toBe(true);
  expect(screen.getByText(/Связность главы проверяется при аудите/)).toBeTruthy();
  fireEvent.click(screen.getByRole('checkbox', {name: 'Сцена 1'}));
  fireEvent.click(screen.getByRole('button', {name: 'Начать последовательную работу'}));
  await waitFor(() => expect(fetcher.mock.calls.some(([url, opts]) => String(url).endsWith('/campaigns') && opts?.method === 'POST')).toBe(true));
  const call = fetcher.mock.calls.find(([url, opts]) => String(url).endsWith('/campaigns') && opts?.method === 'POST')!;
  expect(JSON.parse(String(call[1]?.body))).toMatchObject({branch_id: 'branch', kind: 'write', workflow_mode: 'batch_draft'});
  fireEvent.click(screen.getByRole('button', {name: 'Основная ветка'}));
  expect(mode.value).toBe('guided');
});

it('shows recorded and legacy campaign modes without guessing', async () => {
  await openChapter(3, [
    {id:'1', chapter_id:'c', scene_ids:['s1'], cursor:0, status:'queued', reason:null, job_id:null, workflow_mode:'semi_auto'},
    {id:'2', chapter_id:'c', scene_ids:['s1'], cursor:0, status:'queued', reason:null, job_id:null},
  ]);
  expect(screen.getByText('Режим: Полуавтоматический')).toBeTruthy();
  expect(screen.getByText('Режим: Не указан в данных запуска')).toBeTruthy();
});

it('shows linked batch warnings and clearly marks unverifiable history', async () => {
  await openChapter(3, [
    {id:'1', chapter_id:'c', scene_ids:['s1'], cursor:1, status:'needs_audit', reason:null, job_id:null,
      workflow_mode:'batch_draft', batch_context_required:true, soft_warnings_state:'recorded', soft_warnings:[{scene_id:'s1', revision_id:'revision',
        run_id:'run-1', report_id:'report', severity:'minor', category:'STYLE', quote:'Старая цитата.',
        message:'Повтор ритма', suggestion:'Изменить ритм', reviewer_role:'quality_verifier'}]},
    {id:'2', chapter_id:'c', scene_ids:['s2'], cursor:1, status:'paused_review', reason:null, job_id:null,
      workflow_mode:'batch_draft', batch_context_required:false, soft_warnings_state:'unavailable', soft_warnings:[]},
  ]);
  expect(screen.getByText('Предупреждения для рассмотрения: 1')).toBeTruthy();
  expect(screen.getByText('Перед передачей контекста каждый предыдущий черновик проверяют две модели.')).toBeTruthy();
  expect(screen.getByText('Кампания пишет сцены по отдельности. Связность главы проверяется при аудите.')).toBeTruthy();
  fireEvent.click(screen.getByText('Предупреждения для рассмотрения: 1'));
  expect(screen.getByText('Старая цитата.')).toBeTruthy();
  expect(screen.getByText('Повтор ритма')).toBeTruthy();
  expect(screen.getByText('Независимый литературный проверяющий')).toBeTruthy();
  expect(screen.getByRole('link', {name:'Открыть проверку →'}).getAttribute('href')).toContain('run=run-1');
  expect(screen.getByRole('alert').textContent).toContain('Не удалось подтвердить сохранённые предупреждения');
});

it('does not offer bulk selection for a chapter above the 20 scene limit', async () => {
  await openChapter(21);
  expect((screen.getByRole('button', { name: 'Выбрать все сцены главы' }) as HTMLButtonElement).disabled).toBe(true);
});
