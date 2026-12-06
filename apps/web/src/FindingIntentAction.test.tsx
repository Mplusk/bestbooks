// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { api } from './api';
import { FindingIntentAction } from './FindingIntentAction';
vi.mock('./api', async (original) => ({ ...(await original<typeof import('./api')>()), api: vi.fn() }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });
const finding = { criterion: 'style', severity: 'LOW', quote: 'Письмо улыбнулось.', explanation: 'Олицетворение', recommendation: 'Уточнить' };
const issue = { ...finding, id: 'finding-hash', revision_id: 'rev', step: 2 };
const row = { id: 'run', scene_id: 'scene', current: 'rev', branch: null, issues: [issue], decisions: [{ id: 'old', target: 'finding-hash' }] };
function show(rows: unknown[]) {
  vi.mocked(api).mockImplementation(async (_url, init) => init?.method === 'POST' ? {} : rows);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><FindingIntentAction project="p" book="b" scene="scene" run="run" revision="rev" step={2} finding={finding} /></QueryClientProvider>);
  fireEvent.click(screen.getByText('Оставить по замыслу автора'));
  return client;
}
it('requires an exact existing finding and explicit reason before a version-bound author annotation', async () => {
  const client = show([row]);
  await screen.findByText('Сохранить отметку автора');
  expect(vi.mocked(api).mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false);
  fireEvent.change(screen.getByLabelText('Почему этот приём важен'), { target: { value: 'Сохраняет голос' } });
  fireEvent.click(screen.getByText('Сохранить отметку автора'));
  await waitFor(() => expect(vi.mocked(api).mock.calls.some(([, init]) => init?.method === 'POST')).toBe(true));
  const [url, init] = vi.mocked(api).mock.calls.find(([, opts]) => opts?.method === 'POST')!;
  expect(url).toBe('/projects/p/scenes/scene/lqe/run/decisions');
  expect(JSON.parse(String(init?.body))).toEqual({ target: 'finding-hash', revision_id: 'rev', expected_current_revision: 'rev', previous_id: 'old', action: 'accept_as_is', reason: 'Сохраняет голос' });
  await screen.findByText(/Проверки и условия допуска не изменились/);
  client.clear();
});
it.each([
  { ...row, current: 'new' },
  { ...row, issues: [{ ...issue, quote: 'Подменённый текст' }] },
  { ...row, issues: [issue, { ...issue, id: 'other' }] },
])('does not offer an author annotation without a unique current match', async (unsafe) => {
  const client = show([unsafe]);
  await screen.findByText(/Не удалось однозначно связать замечание/);
  expect(screen.queryByText('Сохранить отметку автора')).toBeNull();
  expect(vi.mocked(api).mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false);
  client.clear();
});
