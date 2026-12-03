// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import * as service from './api';
import { TextSuggestions } from './TextSuggestions';

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it('requests distinct options once and puts the selected option only in the form', async () => {
  let resolve!: (value: unknown) => void;
  const pending = new Promise((r) => { resolve = r; });
  const request = vi.spyOn(service, 'api').mockImplementation(async (path) => {
    if (path.startsWith('/routing')) return { bindings: { planner: { model: 'test-model', connection_id: 'p' } } } as never;
    return pending as never;
  });
  const select = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}><TextSuggestions field="title" value="Исходник" onSelect={select} projectId="project" /></QueryClientProvider>);
  fireEvent.click(screen.getByText('Предложить варианты'));
  await screen.findByText(/test-model/);
  expect(screen.getByText(/Запрос может быть платным/)).toBeTruthy();
  fireEvent.click(screen.getByText('Сгенерировать'));
  fireEvent.click(screen.getByText('Готовим варианты…'));
  expect(request.mock.calls.filter(([path]) => path === '/text-suggestions')).toHaveLength(1);
  resolve({ variants: ['Один', 'Два'], model: 'test-model', provider: 'fake', transport: 'test' });
  await screen.findByText('Один');
  expect(select).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('Выбрать вариант 2'));
  expect(select).toHaveBeenCalledWith('Два');
  expect(screen.getByText(/тестовый транспорт/)).toBeTruthy();
  const body = JSON.parse(String(request.mock.calls.find(([p]) => p === '/text-suggestions')?.[1]?.body));
  expect(body).toMatchObject({ field: 'title', current: 'Исходник', project_id: 'project', count: 3 });
});

it('prevents applying an answer generated for an older field or context', async () => {
  vi.spyOn(service, 'api').mockImplementation(async (path) => path.startsWith('/routing')
    ? { bindings: { writer: { model: 'm', connection_id: 'p' } } } as never
    : { variants: ['Вариант'], model: 'm', provider: 'fake', transport: 'test' } as never);
  const selected = vi.fn();
  const client = new QueryClient();
  const { rerender } = render(<QueryClientProvider client={client}><TextSuggestions field="idea" value="Первая" onSelect={selected} context="А" /></QueryClientProvider>);
  fireEvent.click(screen.getByText('Предложить варианты'));
  await screen.findByText(/Модель: m/);
  fireEvent.click(screen.getByText('Сгенерировать'));
  await screen.findByText('Вариант');
  rerender(<QueryClientProvider client={client}><TextSuggestions field="idea" value="Другая" onSelect={selected} context="А" /></QueryClientProvider>);
  expect((screen.getByText('Выбрать вариант 1') as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText(/Исходный текст или контекст изменился/)).toBeTruthy();
  expect(selected).not.toHaveBeenCalled();
});

it('does not silently truncate suggestions exceeding the field limit', async () => {
  vi.spyOn(service, 'api').mockImplementation(async (path) => path.startsWith('/routing')
    ? { bindings: { planner: { model: 'm', connection_id: 'p' } } } as never
    : { variants: ['слишком длинно'], model: 'm', provider: 'fake', transport: 'test' } as never);
  render(<QueryClientProvider client={new QueryClient()}><TextSuggestions field="title" value="" onSelect={vi.fn()} maxLength={3} /></QueryClientProvider>);
  fireEvent.click(screen.getByText('Предложить варианты'));
  await screen.findByText(/Модель: m/);
  fireEvent.click(screen.getByText('Сгенерировать'));
  await screen.findByText('слишком длинно');
  await waitFor(() => expect((screen.getByText('Выбрать вариант 1') as HTMLButtonElement).disabled).toBe(true));
});

it('does not send overlong user text or context to the service', async () => {
  const request = vi.spyOn(service, 'api').mockResolvedValue({ bindings: { planner: { model: 'm', connection_id: 'p' } } } as never);
  render(<QueryClientProvider client={new QueryClient()}><TextSuggestions field="idea" value={'я'.repeat(8001)} onSelect={vi.fn()} /></QueryClientProvider>);
  fireEvent.click(screen.getByText('Предложить варианты'));
  await screen.findByText(/Модель: m/);
  expect(screen.getByText(/превышает 8000 символов/)).toBeTruthy();
  expect((screen.getByText('Сгенерировать') as HTMLButtonElement).disabled).toBe(true);
  expect(request.mock.calls.some(([path]) => path === '/text-suggestions')).toBe(false);
});
