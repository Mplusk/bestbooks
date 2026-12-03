// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import * as api from './api';
import { RoutingRoles } from './RoutingRoles';

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it('stages a role change through the wizard and saves only after explicit confirmation', async () => {
  const request = vi.spyOn(api, 'api').mockImplementation(async (path) => {
    if (path === '/projects') return [] as never;
    if (path.startsWith('/providers/d/models')) return { items: [{ id: 'deepseek-flash', state: 'available', input_limit: null, output_limit: null, methods: [] }], next_cursor: null } as never;
    return {} as never;
  });
  vi.spyOn(api, 'allModels').mockResolvedValue({ items: [{ id: 'deepseek-flash', state: 'available', input_limit: null, output_limit: null, methods: [] }], next_cursor: null, is_stale: false, status: 'ready', error: null, last_success_at: null, last_attempt_at: null });
  const provider = { id: 'd', provider: 'deepseek' as const, name: 'DeepSeek', status: 'ready', enabled: true, last_success_at: null, error: null };
  const initial = { preset: 'gemini', presets: ['gemini', 'custom'], roles: ['extractor', 'writer'], bindings: { writer: { connection_id: 'g', model: 'gemini-existing' } } };
  render(<QueryClientProvider client={new QueryClient()}><RoutingRoles initial={initial} providers={[provider]} onSaved={vi.fn()} /></QueryClientProvider>);
  fireEvent.click(screen.getByText('Настроить роль пошагово'));
  fireEvent.change(screen.getByLabelText('Профиль для мастера'), { target: { value: 'custom' } });
  fireEvent.change(screen.getByLabelText('Какую роль настроить'), { target: { value: 'extractor' } });
  fireEvent.click(screen.getByText('Далее к выбору модели'));
  const wizard = screen.getByLabelText('Мастер назначения роли');
  fireEvent.change(within(wizard).getByLabelText('Подключение'), { target: { value: 'd' } });
  await waitFor(() => expect(within(wizard).getByRole('option', { name: /deepseek-flash/ })).toBeTruthy());
  fireEvent.change(within(wizard).getByLabelText('Модель'), { target: { value: 'deepseek-flash' } });
  fireEvent.click(within(wizard).getByText('Проверить выбор'));
  expect(request.mock.calls.some(([path, opts]) => path === '/routing' && opts?.method === 'PUT')).toBe(false);
  fireEvent.click(within(wizard).getByText('Применить к форме'));
  expect(request.mock.calls.some(([path, opts]) => path === '/routing' && opts?.method === 'PUT')).toBe(false);
  fireEvent.click(screen.getByText('Сохранить назначения'));
  await waitFor(() => expect(request.mock.calls.some(([path, opts]) => path === '/routing' && opts?.method === 'PUT')).toBe(true));
  const call = request.mock.calls.find(([path, opts]) => path === '/routing' && opts?.method === 'PUT');
  const sent = JSON.parse(String(call?.[1]?.body));
  expect(sent.preset).toBe('custom');
  expect(sent.bindings.extractor.model).toBe('deepseek-flash');
  expect(sent.bindings.writer.model).toBe('gemini-existing');
});

it('closes the wizard without changing the existing profile or writing', () => {
  const request = vi.spyOn(api, 'api').mockResolvedValue({ items: [] } as never);
  render(<QueryClientProvider client={new QueryClient()}><RoutingRoles initial={{ preset: 'gemini', presets: ['gemini', 'custom'], roles: ['writer'], bindings: {} }} providers={[]} onSaved={vi.fn()} /></QueryClientProvider>);
  fireEvent.click(screen.getByText('Настроить роль пошагово'));
  fireEvent.change(screen.getByLabelText('Профиль для мастера'), { target: { value: 'custom' } });
  fireEvent.click(screen.getByText('Закрыть мастер'));
  expect((screen.getByLabelText('Профиль') as HTMLSelectElement).value).toBe('gemini');
  expect(request.mock.calls.some(([path, opts]) => path === '/routing' && opts?.method === 'PUT')).toBe(false);
});
