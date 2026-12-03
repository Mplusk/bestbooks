// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import * as api from './api';
import { RoutingRoles } from './RoutingRoles';

vi.mock('./Readiness', () => ({ Readiness: () => null }));
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it('validates, sets and clears independent primary and fallback output limits', async () => {
  const request = vi.spyOn(api, 'api').mockResolvedValue([]);
  const saved = vi.fn();
  const target = { connection_id: 'c', model: 'm', output_limit: 1024 };
  const fallback = { ...target, model: 'other', reasons: ['model_unavailable'] };
  const initial = {
    preset: 'custom',
    presets: ['custom'],
    roles: ['extractor'],
    bindings: { extractor: { ...target, fallbacks: [fallback] } },
  };
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RoutingRoles initial={initial} providers={[]} onSaved={saved} />
    </QueryClientProvider>,
  );
  const [primary, reserve] = screen.getAllByLabelText(/Лимит ответа/);
  const save = screen.getByText('Сохранить назначения');
  fireEvent.change(reserve, { target: { value: '64001' } });
  fireEvent.click(save);
  expect(screen.getByRole('alert').textContent).toContain('целое число');
  expect(saved).not.toHaveBeenCalled();
  fireEvent.change(primary, { target: { value: '32000' } });
  fireEvent.change(reserve, { target: { value: '' } });
  fireEvent.click(save);
  await waitFor(() => expect(saved).toHaveBeenCalledOnce());
  const options = request.mock.calls.find(([path]) => path === '/routing')?.[1];
  expect(JSON.parse(String(options?.body)).bindings.extractor).toEqual({
    ...target,
    output_limit: 32000,
    fallbacks: [{ ...fallback, output_limit: null }],
  });
});
