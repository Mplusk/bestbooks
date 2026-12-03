// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import * as api from './api';
import { AISettings } from './workspace';
import { ModelProbe } from './ModelProbe';
import { RoutingRoles } from './RoutingRoles';

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it('creates a DeepSeek connection with an API key', async () => {
  const request = vi.spyOn(api, 'api').mockImplementation(async (path) => {
    if (path === '/providers') return { items: [] } as never;
    if (path === '/routing') return { roles: [], bindings: {}, preset: 'custom', presets: [] } as never;
    return {} as never;
  });
  render(<QueryClientProvider client={new QueryClient()}><AISettings /></QueryClientProvider>);
  fireEvent.change(screen.getByLabelText('Провайдер'), { target: { value: 'deepseek' } });
  fireEvent.change(screen.getByLabelText('Название'), { target: { value: 'DeepSeek тест' } });
  fireEvent.change(screen.getByLabelText('API-ключ'), { target: { value: 'test-deepseek-key' } });
  fireEvent.click(screen.getByText('Подключить'));
  await waitFor(() => expect(request.mock.calls.some(([path, opts]) => path === '/providers' && opts?.method === 'POST')).toBe(true));
  const call = request.mock.calls.find(([path, opts]) => path === '/providers' && opts?.method === 'POST');
  expect(JSON.parse(String(call?.[1]?.body))).toEqual({ provider: 'deepseek', name: 'DeepSeek тест', api_key: 'test-deepseek-key' });
});

it('probes a DeepSeek model using Chat Completions', async () => {
  const request = vi.spyOn(api, 'api').mockResolvedValue({ result: 'supported', qualification: 'unverified' });
  const model = { id: 'deepseek-chat', state: 'available', input_limit: null, output_limit: null, methods: [] };
  render(<QueryClientProvider client={new QueryClient()}><ModelProbe connectionId="d" provider="deepseek" model={model} /></QueryClientProvider>);
  expect(screen.queryByText('Interactions')).toBeNull();
  expect(screen.queryByText('Эмбеддинги')).toBeNull();
  fireEvent.change(screen.getByLabelText('Тип проверки'), { target: { value: 'structured' } });
  fireEvent.change(screen.getByLabelText('API'), { target: { value: 'chatCompletions' } });
  fireEvent.click(screen.getByText('Проверить модель'));
  await waitFor(() => expect(request).toHaveBeenCalledOnce());
  expect(JSON.parse(String(request.mock.calls[0][1]?.body))).toEqual({ model: 'deepseek-chat', operation: 'structured', family: 'chatCompletions' });
});

it('assigns a DeepSeek catalog model to an AI role', async () => {
  const request = vi.spyOn(api, 'api').mockImplementation(async (path) => {
    if (path === '/projects') return [] as never;
    if (path.startsWith('/providers/d/models')) return { items: [{ id: 'deepseek-chat', state: 'available', input_limit: null, output_limit: null, methods: [] }], next_cursor: null } as never;
    return {} as never;
  });
  const saved = vi.fn();
  const provider = { id: 'd', provider: 'deepseek' as const, name: 'DeepSeek', status: 'ready', enabled: true, last_success_at: null, error: null };
  const initial = { preset: 'custom', presets: ['custom'], roles: ['extractor'], bindings: { extractor: { connection_id: 'd', model: 'deepseek-chat' } } };
  render(<QueryClientProvider client={new QueryClient()}><RoutingRoles initial={initial} providers={[provider]} onSaved={saved} /></QueryClientProvider>);
  expect(screen.getByText('Chat Completions')).toBeTruthy();
  await waitFor(() => expect(screen.getAllByText(/deepseek-chat/).length).toBeGreaterThan(0));
  fireEvent.click(screen.getByText('Сохранить назначения'));
  await waitFor(() => expect(saved).toHaveBeenCalledOnce());
  const call = request.mock.calls.find(([path]) => path === '/routing');
  expect(JSON.parse(String(call?.[1]?.body)).bindings.extractor.model).toBe('deepseek-chat');
});
