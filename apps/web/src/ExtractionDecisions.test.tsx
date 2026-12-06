// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ExtractionDecisions } from './ExtractionDecisions';
import { api } from './api';
vi.mock('./api', () => ({ api: vi.fn() }));
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});
it('opens the requested fact and correction mode without saving a decision', async () => {
  const fact = { id: 'f', subject: 'Тим', predicate: 'status', value: 'дома', quote: 'Тим дома.' };
  vi.mocked(api).mockImplementation(async (url) => url.endsWith('/decisions')
    ? { fact, can_set_anchor: false, history: [], predicates: [], revision_id: 'rev', evidence_fingerprint: 'fingerprint' }
    : []);
  const client = new QueryClient();
  render(<QueryClientProvider client={client}><ExtractionDecisions project="p" scene="s" run="r" ids={['f']} output={{ facts: [fact] }} initialFactId="f" initialMode="correct_assertion" /></QueryClientProvider>);
  expect((await screen.findAllByText('Тим дома.')).length).toBeGreaterThan(0);
  expect((screen.getByLabelText('Выберите утверждение') as HTMLSelectElement).value).toBe('f');
  expect(screen.getByText('Исправить утверждение')).toBeTruthy();
  expect(vi.mocked(api).mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false);
  client.clear();
});
it('uses the reviewed source and the latest revoked version when assigning a card', async () => {
  const fact = { subject: 'Он', predicate: 'status', value: 'проснулся', quote: 'Он проснулся.' };
  const path = '/projects/p/scenes/s/extractions/r/f/decisions';
  vi.mocked(api).mockImplementation(async (url) =>
    url.endsWith('/entities')
      ? [{ id: 'hero', name: 'Герой', kind: 'character' }]
      : url === path
        ? {
            fact,
            can_set_anchor: true,
            history: [
              {
                kind: 'resolve_entity',
                slot: 'subject',
                version: 2,
                active: false,
                reason: 'Неточно',
                payload: {},
              },
            ],
            predicates: [],
            revision_id: 'rev',
            original_manifest_hash: 'manifest',
            original_output_hash: 'output',
            evidence_fingerprint: 'evidence',
            context_hash: 'ctx',
          }
        : [],
  );
  const client = new QueryClient();
  render(
    <QueryClientProvider client={client}>
      <ExtractionDecisions project="p" scene="s" run="r" ids={['f']} output={{ facts: [fact] }} />
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByLabelText(/Выберите утверждение/), { target: { value: 'f' } });
  await screen.findByText('Он проснулся.');
  fireEvent.change(await screen.findByLabelText(/Связать с карточкой/), { target: { value: 'hero' } });
  fireEvent.change(screen.getByLabelText('Основание решения'), { target: { value: 'Из предыдущей фразы' } });
  fireEvent.click(screen.getByText('Записать решение'));
  await waitFor(() =>
    expect(vi.mocked(api).mock.calls.some(([, init]) => init?.method === 'POST')).toBe(true),
  );
  const [url, init] = vi.mocked(api).mock.calls.find(([, init]) => init?.method === 'POST')!;
  expect(url).toBe(path);
  expect(JSON.parse(String(init?.body))).toEqual({
    kind: 'resolve_entity',
    active: true,
    target: 'subject',
    entity_id: 'hero',
    reason: 'Из предыдущей фразы',
    expected_version: 2,
    expected_revision_id: 'rev',
    expected_manifest_hash: 'manifest',
    expected_output_hash: 'output',
    expected_evidence_fingerprint: 'evidence',
    expected_context_hash: 'ctx',
  });
  await screen.findByText(/Запустите новую проверку/);
  client.clear();
});
it('binds only explicitly confirmed story time to the displayed evidence and anchor version', async () => {
  const fact = {
    id: 'f',
    subject: 'Герой',
    predicate: 'status',
    value: 'дома',
    quote: 'Он дома.',
    start_offset: 0,
    end_offset: 8,
    quote_sha256: 'sha',
  };
  const anchor = { at: '1', calendar_id: 'story', layer: 'reality', justification: 'По плану', version: 3 };
  vi.mocked(api).mockImplementation(async (url, init) => {
    if (init?.method === 'PUT') return { at: '9007199254740993', version: 4 };
    return url.endsWith('/decisions')
      ? { fact, anchor, can_set_anchor: true, history: [], predicates: [], revision_id: 'rev', evidence_fingerprint: 'fingerprint' }
      : [];
  });
  const client = new QueryClient();
  render(
    <QueryClientProvider client={client}>
      <ExtractionDecisions project="p" scene="s" run="r" ids={['f']} output={{ facts: [fact] }} />
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByLabelText(/Выберите утверждение/), { target: { value: 'f' } });
  fireEvent.click(await screen.findByText(/Время утверждения · story · 1/));
  fireEvent.change(screen.getByLabelText(/Момент утверждения/), { target: { value: '9007199254740993' } });
  const submit = screen.getByText('Обновить время утверждения');
  fireEvent.click(submit);
  expect(vi.mocked(api).mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(false);
  fireEvent.click(screen.getByLabelText('Цитата, версия и время сверены'));
  fireEvent.click(submit);
  await screen.findByText(/Записан момент 9007199254740993/);
  const [url, init] = vi.mocked(api).mock.calls.find(([, init]) => init?.method === 'PUT')!;
  expect(url).toBe('/projects/p/scenes/s/assertion-time-anchor');
  expect(JSON.parse(String(init?.body))).toEqual({
    expected_revision_id: 'rev',
    fact_id: 'f',
    expected_evidence_fingerprint: 'fingerprint',
    expected_version: 3,
    at: '9007199254740993',
    calendar_id: 'story',
    layer: 'reality',
    justification: 'По плану',
  });
  client.clear();
});

it.each([
  { canSet: true, showsForm: true },
  { canSet: false, showsForm: false },
])('uses server eligibility for an accepted scene ($canSet)', async ({ canSet, showsForm }) => {
  const fact = { id: 'f', subject: 'Тим', predicate: 'location', value: 'дом', quote: 'Тим дома.',
    start_offset: 0, end_offset: 9, quote_sha256: 'sha' };
  vi.mocked(api).mockImplementation(async (url) =>
    url.endsWith('/decisions')
      ? { fact, accepted: true, can_set_anchor: canSet, anchor: null, history: [], predicates: [],
          revision_id: 'rev', evidence_fingerprint: 'fingerprint' }
      : []);
  const client = new QueryClient();
  render(<QueryClientProvider client={client}>
    <ExtractionDecisions project="p" scene="s" run="r" ids={['f']} output={{ facts: [fact] }} />
  </QueryClientProvider>);
  fireEvent.change(screen.getByLabelText(/Выберите утверждение/), { target: { value: 'f' } });
  fireEvent.click(await screen.findByText(/Время утверждения · не задано/));
  if (showsForm) {
    expect(screen.getByText('Записать время утверждения')).toBeTruthy();
  } else {
    expect(screen.queryByText('Записать время утверждения')).toBeNull();
    expect(screen.getByText(/Для изменения времени нужна новая версия сцены/)).toBeTruthy();
  }
  client.clear();
});
