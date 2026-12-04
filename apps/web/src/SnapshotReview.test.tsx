// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { SnapshotReview } from './SnapshotReview';
import { webcrypto, createHash } from 'node:crypto';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const hash = 'a'.repeat(64);
function renderReview(current = true) {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <SnapshotReview projectId="p" sceneId="s" validationId="check" revisionId="r" omissions={[]} snapshotHash={hash} current={current} disabled={false} />
  </QueryClientProvider>);
}
it('starts exactly the displayed snapshot and explains the limits', async () => {
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => init?.method === 'POST'
    ? Response.json({ id: 'job' }, { status: 202 }) : Response.json({ items: [] }));
  vi.stubGlobal('fetch', fetcher);
  renderReview();
  expect(screen.getByText(/факты в канон не добавляются/)).toBeTruthy();
  const button = screen.getByRole('button', { name: /Проверить снимок/ });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith(
    '/api/v1/projects/p/scenes/s/correction-snapshot-reviews', expect.objectContaining({ method: 'POST', body: JSON.stringify({ validation_id: 'check', expected_snapshot_hash: hash }) }),
  ));
});
it('restores a reviewer finding and blocks an obsolete revision', async () => {
  const job = { id: 'j', kind: 'correction_review', scene_id: 's', status: 'paused_review', error: 'Требуется разбор', source_manifest: { correction_snapshot: { snapshot_hash: hash } }, steps: [{ role: 'snapshot_reviewer_a', actual_model: 'model', output: { items: [{ status: 'FAIL', quote: 'Письмо на столе', reason: 'Не подтверждено' }] } }] };
  vi.stubGlobal('fetch', vi.fn(async (url: string) => Response.json(url.includes('/jobs/j') ? job : { items: [job] })));
  renderReview(false);
  expect(await screen.findByText(/Не подтверждено/)).toBeTruthy();
  expect(screen.getByText(/другой версии сцены/)).toBeTruthy();
  expect((screen.getByRole('button', { name: /Проверить снимок/ }) as HTMLButtonElement).disabled).toBe(true);
});
it('starts the corrected review only from an independently checked parent', async () => {
  const job = { id: 'parent', kind: 'correction_review', scene_id: 's', status: 'succeeded', source_manifest: { correction_snapshot: { snapshot_hash: hash } }, steps: [] };
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => init?.method === 'POST' ? Response.json({ id: 'new' }, { status: 202 }) : Response.json(url.includes('/jobs/parent') ? job : { items: [job] }));
  vi.stubGlobal('fetch', fetcher);
  renderReview();
  fireEvent.click(await screen.findByRole('button', { name: 'Проверить исправленное извлечение' }));
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith('/api/v1/projects/p/scenes/s/correction-snapshot-reviews', expect.objectContaining({ method: 'POST', body: JSON.stringify({ validation_id: 'check', expected_snapshot_hash: hash, parent_review_run_id: 'parent' }) })));
});
it('shows remarks and saved versions from the corrected review', async () => {
  const parent = { id: 'parent', kind: 'correction_review', scene_id: 's', status: 'succeeded', source_manifest: { correction_snapshot: { snapshot_hash: hash } }, steps: [] };
  const child = { id: 'child', kind: 'correction_review', scene_id: 's', status: 'paused_review', source_manifest: { correction_snapshot: { snapshot_hash: 'b'.repeat(64), parent_snapshot_hash: hash }, omission_proposal_versions: [{ version: 2 }] }, steps: [{ role: 'snapshot_reviewer_b', output: { extraction_span_assessments: [{ status: 'MISSING', reason: 'Пропущен фрагмент', omissions: [{ quote: 'Письмо упало', description: 'Не учтено падение' }] }] } }] };
  vi.stubGlobal('fetch', vi.fn(async (url: string) => Response.json(url.endsWith('/jobs/parent') ? parent : url.endsWith('/jobs/child') ? child : { items: [child, parent] })));
  renderReview();
  expect(await screen.findByText(/версии предложений: 2/)).toBeTruthy();
  expect(screen.getByText(/Не учтено падение/)).toBeTruthy();
});
it('starts intention review from the checked parent and derivative', async () => {
  vi.stubGlobal('crypto', webcrypto);
  const issue = { quote: 'Письмо', description: 'Пропуск' };
  const omissionHash = createHash('sha256').update(JSON.stringify({description: issue.description, quote: issue.quote})).digest('hex');
  const parent = { id: 'parent', kind: 'correction_review', scene_id: 's', status: 'succeeded', source_manifest: { correction_snapshot: { snapshot_hash: hash } }, steps: [] };
  const child = { id: 'child', kind: 'correction_review', scene_id: 's', status: 'succeeded', source_manifest: { correction_snapshot: { snapshot_hash: 'b'.repeat(64), parent_snapshot_hash: hash } }, steps: [] };
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => init?.method === 'POST' ? Response.json({ id: 'new' }, { status: 202 }) : Response.json(url.endsWith('/jobs/parent') ? parent : url.endsWith('/jobs/child') ? child : url.endsWith('/entities') ? [] : url.endsWith('/omission-proposals') ? {items: [{id: 'proposal', omission_hash: omissionHash, version: 1, payload: {predicate: 'intention', value: 'показать письмо'}}]} : { items: [child, parent] }));
  vi.stubGlobal('fetch', fetcher);
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}><SnapshotReview projectId="p" sceneId="s" validationId="check" revisionId="r" omissions={[issue]} snapshotHash={hash} current disabled={false}/></QueryClientProvider>);
  const button = await screen.findByRole('button', {name:'Проверить намерение двумя моделями'});
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith('/api/v1/projects/p/scenes/s/intention-reviews', expect.objectContaining({method:'POST', body:JSON.stringify({validation_id:'check', parent_review_run_id:'parent', derivative_run_id:'child', proposal_id:'proposal'})})));
});
it('saves an explicitly incomplete report only with the checked intention', async () => {
  vi.stubGlobal('crypto', webcrypto);
  const issue = { quote: 'Письмо', description: 'Пропуск' };
  const omissionHash = createHash('sha256').update(JSON.stringify({description: issue.description, quote: issue.quote})).digest('hex');
  const parent = { id: 'parent', kind: 'correction_review', scene_id: 's', status: 'succeeded', source_manifest: { correction_snapshot: { snapshot_hash: hash } }, steps: [] };
  const child = { id: 'child', kind: 'correction_review', scene_id: 's', status: 'succeeded', source_manifest: { correction_snapshot: { snapshot_hash: 'b'.repeat(64), parent_snapshot_hash: hash } }, steps: [] };
  const intention = { id: 'intent', kind: 'intention_review', scene_id: 's', status: 'succeeded', source_manifest: { intention_review_context: {validation_id: 'check', proposal_id: 'proposal', derivative_run_id: 'child'} }, steps: [] };
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => init?.method === 'POST' ? Response.json({status: 'INCONCLUSIVE'}, { status: 201 }) : Response.json(url.endsWith('/jobs/parent') ? parent : url.endsWith('/jobs/child') ? child : url.endsWith('/jobs/intent') ? intention : url.endsWith('/entities') ? [] : url.endsWith('/omission-proposals') ? {items: [{id: 'proposal', omission_hash: omissionHash, version: 1, payload: {predicate: 'intention', value: 'показать письмо'}}]} : { items: [intention, child, parent] }));
  vi.stubGlobal('fetch', fetcher);
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}><SnapshotReview projectId="p" sceneId="s" validationId="check" revisionId="r" canonHeadId="head" omissions={[issue]} snapshotHash={hash} current disabled={false}/></QueryClientProvider>);
  const button = await screen.findByRole('button', {name:'Сохранить отчёт о проверке'});
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith('/api/v1/projects/p/scenes/s/correction-validation-reports', expect.objectContaining({method:'POST', body:JSON.stringify({expected_revision_id:'r', expected_canon_head_id:'head', original_validation_id:'check', snapshot_review_run_id:'parent', derivative_review_run_id:'child', intention_review_run_ids:['intent']})})));
  expect(await screen.findByText(/Проверка не завершена/)).toBeTruthy();
});
