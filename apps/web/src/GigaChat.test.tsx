// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import * as api from './api';
import { AISettings } from './workspace';
import { ModelProbe } from './ModelProbe';
import { RoutingRoles } from './RoutingRoles';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it('creates a GigaChat connection using the entered authorization key', async () => {
  const request = vi.spyOn(api, 'api').mockImplementation(async (path) => {
    if (path === '/providers') return { items: [] } as never;
    if (path === '/routing') return { roles: [], bindings: {}, preset: 'custom', presets: [] } as never;
    return {} as never;
  });
  render(<QueryClientProvider client={new QueryClient()}><AISettings /></QueryClientProvider>);
  fireEvent.change(screen.getByLabelText('Провайдер'), { target: { value: 'gigachat' } });
  fireEvent.change(screen.getByLabelText(/Область доступа GigaChat/), { target: { value: 'GIGACHAT_API_B2B' } });
  fireEvent.change(screen.getByLabelText('Название'), { target: { value: 'Сбер' } });
  fireEvent.change(screen.getByLabelText('Ключ авторизации GigaChat'), { target: { value: 'test-authorization' } });
  fireEvent.click(screen.getByText('Подключить'));
  await waitFor(() => expect(request.mock.calls.some(([path, opts]) =>
    path === '/providers' && opts?.method === 'POST' && JSON.parse(String(opts.body)).provider === 'gigachat'
  )).toBe(true));
  const call = request.mock.calls.find(([path, opts]) => path === '/providers' && opts?.method === 'POST');
  expect(JSON.parse(String(call?.[1]?.body))).toEqual({ provider: 'gigachat', name: 'Сбер', api_key: 'test-authorization', gigachat_scope: 'GIGACHAT_API_B2B' });
});

it('probes GigaChat using its own API family', async () => {
  const request = vi.spyOn(api, 'api').mockResolvedValue({ result: 'supported', qualification: 'unverified' });
  const model = { id: 'GigaChat-3-Ultra', state: 'available', input_limit: null, output_limit: null, methods: [] };
  render(<QueryClientProvider client={new QueryClient()}><ModelProbe connectionId="g" provider="gigachat" model={model} /></QueryClientProvider>);
  expect(screen.queryByText('Interactions')).toBeNull();
  fireEvent.change(screen.getByLabelText('Тип проверки'), { target: { value: 'structured' } });
  fireEvent.change(screen.getByLabelText('API'), { target: { value: 'chatCompletions' } });
  fireEvent.click(screen.getByText('Проверить модель'));
  await waitFor(() => expect(request).toHaveBeenCalledOnce());
  expect(JSON.parse(String(request.mock.calls[0][1]?.body))).toEqual({ model: 'GigaChat-3-Ultra', operation: 'structured', family: 'chatCompletions' });
});

it('allows a GigaChat model to be assigned to an AI role', async () => {
  const request = vi.spyOn(api, 'api').mockImplementation(async (path) => {
    if (path === '/projects') return [] as never;
    if (path.startsWith('/providers/g/models')) return { items: [
      { id: 'GigaChat-3-Ultra', state: 'available', input_limit: null, output_limit: null, methods: [] },
    ], next_cursor: null } as never;
    return {} as never;
  });
  const saved = vi.fn();
  const provider = { id: 'g', provider: 'gigachat' as const, name: 'Сбер', status: 'ready',
    enabled: true, last_success_at: null, error: null };
  const initial = { preset: 'custom', presets: ['custom'], roles: ['extractor'],
    bindings: { extractor: { connection_id: 'g', model: 'GigaChat-3-Ultra' } } };
  render(<QueryClientProvider client={new QueryClient()}><RoutingRoles initial={initial} providers={[provider]} onSaved={saved} /></QueryClientProvider>);
  expect(screen.getByText('Chat Completions')).toBeTruthy();
  expect(screen.queryByText('Interactions')).toBeNull();
  await waitFor(() => expect(screen.getAllByText(/GigaChat-3-Ultra/).length).toBeGreaterThan(0));
  fireEvent.click(screen.getByText('Сохранить назначения'));
  await waitFor(() => expect(saved).toHaveBeenCalledOnce());
  const call = request.mock.calls.find(([path]) => path === '/routing');
  expect(JSON.parse(String(call?.[1]?.body)).bindings.extractor.model).toBe('GigaChat-3-Ultra');
});
