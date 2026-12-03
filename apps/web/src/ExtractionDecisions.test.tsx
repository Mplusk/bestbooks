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
it('uses the reviewed source and the latest revoked version when assigning a card', async () => {
  const fact = { subject: 'Он', predicate: 'status', value: 'проснулся', quote: 'Он проснулся.' };
  const path = '/projects/p/scenes/s/extractions/r/f/decisions';
  vi.mocked(api).mockImplementation(async (url) =>
    url.endsWith('/entities')
      ? [{ id: 'hero', name: 'Герой', kind: 'character' }]
      : url === path
        ? {
            fact,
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
