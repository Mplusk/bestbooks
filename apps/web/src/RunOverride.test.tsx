// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { expect, it, vi } from 'vitest';
import { RunOverride } from './RunOverride';
import { allModels, api } from './api';

vi.mock('./api', () => ({ api: vi.fn(), allModels: vi.fn() }));

it('passes an explicit output budget only to the selected run and role', async () => {
  vi.mocked(api).mockResolvedValue({ items: [{ id: 'deep', enabled: true, name: 'DeepSeek', provider: 'deepseek' }] });
  vi.mocked(allModels).mockResolvedValue({
    items: [{ id: 'deepseek-v4-pro', state: 'available', input_limit: null, output_limit: null, methods: [] }],
    next_cursor: null, is_stale: false, status: 'ready', error: null, last_success_at: null, last_attempt_at: null,
  });
  const onChange = vi.fn();
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}>
    <RunOverride kind="review" onChange={onChange} />
  </QueryClientProvider>);

  fireEvent.click(screen.getByText('Модель для этого запуска'));
  fireEvent.change(screen.getByLabelText('Роль для запуска'), { target: { value: 'extractor' } });
  await screen.findByRole('option', { name: 'DeepSeek' });
  fireEvent.change(screen.getByLabelText('Подключение'), { target: { value: 'deep' } });
  await screen.findByRole('option', { name: /deepseek-v4-pro/ });
  fireEvent.change(screen.getByLabelText('Модель', { exact: true }), { target: { value: 'deepseek-v4-pro' } });
  const budget = screen.getByLabelText('Лимит ответа для запуска, токенов');
  fireEvent.change(budget, { target: { value: '128000' } });
  expect(onChange).toHaveBeenLastCalledWith({
    extractor: { connection_id: 'deep', model: 'deepseek-v4-pro', family: null, output_limit: 128000 },
  }, false);

  fireEvent.change(budget, { target: { value: '128001' } });
  expect(onChange).toHaveBeenLastCalledWith(null, true);
  fireEvent.change(screen.getByLabelText('Роль для запуска'), { target: { value: 'style_reviewer' } });
  expect(onChange).toHaveBeenLastCalledWith({
    style_reviewer: { connection_id: 'deep', model: 'deepseek-v4-pro', family: null },
  }, false);
  view.unmount();
  client.clear();
});
