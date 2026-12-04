// @vitest-environment jsdom
import { webcrypto, createHash } from 'node:crypto';
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { OmissionProposals } from './OmissionProposals';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
it('saves an explicitly timed version bound to the exact omission', async () => {
  vi.stubGlobal('crypto', webcrypto);
  const issue = { quote: 'Письмо лежало на столе.', description: 'Пропущено место.' };
  const expectedHash = createHash('sha256').update(JSON.stringify({ description: issue.description, quote: issue.quote })).digest('hex');
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => init?.method === 'POST' ? Response.json({ id: 'one' }, { status: 201 }) : Response.json(url.endsWith('/entities') ? [{ id: 'e', name: 'Письмо' }] : { items: [] }));
  vi.stubGlobal('fetch', fetcher);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <OmissionProposals projectId="p" sceneId="s" validationId="v" revisionId="r" snapshotHash={'a'.repeat(64)} omissions={[issue]} disabled={false} onReady={() => {}} />
  </QueryClientProvider>);
  await screen.findByText('Письмо');
  fireEvent.change(screen.getByLabelText('Сущность'), { target: { value: 'e' } });
  fireEvent.change(screen.getByLabelText('Тип факта'), { target: { value: 'location' } });
  fireEvent.change(screen.getByLabelText('Значение'), { target: { value: 'стол' } });
  fireEvent.change(screen.getByLabelText('Время события'), { target: { value: '101' } });
  fireEvent.change(screen.getByLabelText('Точная цитата, подтверждающая время'), { target: { value: issue.quote } });
  fireEvent.change(screen.getByLabelText('Основание времени'), { target: { value: 'Порядок событий' } });
  const button = screen.getByRole('button', { name: 'Сохранить предложение' });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith('/api/v1/projects/p/scenes/s/validations/v/omission-proposals', expect.objectContaining({ method: 'POST', body: JSON.stringify({ expected_revision_id: 'r', expected_snapshot_hash: 'a'.repeat(64), omission_hash: expectedHash, expected_version: 0, subject_entity_id: 'e', predicate: 'location', value: 'стол', timing: { at: '101', calendar_id: 'story', layer: 'reality', justification: 'Порядок событий', quote: issue.quote } }) })));
  expect(await screen.findByText(/канон не изменён/)).toBeTruthy();
});

it('preserves actor, intended action, object and recipient as a private proposal', async () => {
  vi.stubGlobal('crypto', webcrypto);
  const issue = { quote: 'решил показать письмо Соне', description: 'Пропущено решение.' };
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => init?.method === 'POST' ? Response.json({ id: 'one' }, { status: 201 }) : Response.json(url.endsWith('/entities') ? [{ id: 'tim', name: 'Тим', kind: 'character' }, { id: 'letter', name: 'Письмо', kind: 'item' }, { id: 'sonya', name: 'Соня', kind: 'character' }] : { items: [] }));
  vi.stubGlobal('fetch', fetcher);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <OmissionProposals projectId="p" sceneId="s" validationId="v" revisionId="r" snapshotHash={'a'.repeat(64)} omissions={[issue]} disabled={false} onReady={() => {}} />
  </QueryClientProvider>);
  await screen.findByText('Тим');
  fireEvent.change(screen.getByLabelText('Сущность'), { target: { value: 'tim' } });
  fireEvent.change(screen.getByLabelText('Тип факта'), { target: { value: 'intention' } });
  for (const [label, value] of [['Значение', 'показать письмо'], ['Цитата с действующим персонажем', 'Кот Тим'], ['Цитата о решении', 'решил показать'], ['Цитата с предметом', 'письмо'], ['Цитата с адресатом', 'Соне'], ['Время события', '101'], ['Точная цитата, подтверждающая время', issue.quote], ['Основание времени', 'Утром']]) fireEvent.change(screen.getByLabelText(label), { target: { value } });
  fireEvent.change(screen.getByLabelText('Предмет'), { target: { value: 'letter' } });
  fireEvent.change(screen.getByLabelText('Адресат'), { target: { value: 'sonya' } });
  const button = screen.getByRole('button', { name: 'Сохранить предложение' });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
  await waitFor(() => {
    const sent = fetcher.mock.calls.find(([, init]) => init?.method === 'POST')?.[1];
    expect(sent).toBeTruthy();
    expect(JSON.parse(String(sent?.body)).intention).toEqual({actor_entity_id: 'tim', actor_quote: 'Кот Тим', action_quote: 'решил показать', object_entity_id: 'letter', object_quote: 'письмо', recipient_entity_id: 'sonya', recipient_quote: 'Соне', modality: 'narrated_intention', visibility: 'actor_only'});
  });
});
