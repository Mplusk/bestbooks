// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import * as service from './api';
import { TextSuggestions } from './TextSuggestions';

afterEach(() => { cleanup(); localStorage.clear(); vi.restoreAllMocks(); });
const routing = { bindings: { planner: { model: 'writer', connection_id: 'a' }, style_reviewer: { model: 'critic', connection_id: 'b' } } };
const providers = { items: [{ id: 'a', name: 'Первое', provider: 'openai', enabled: true }, { id: 'b', name: 'Второе', provider: 'gemini', enabled: true }] };
const input = { field: 'title', current: 'Исходник', context: '', project_id: 'project', book_id: null, instructions: '', count: 3 };
const result = { id: 'id', status: 'succeeded', phase: 'review', context_current: true, input, variants: ['Один', 'Два'], model: 'writer', provider: 'a', review_model: 'critic', review_provider: 'b', transport: 'test' };
const view = (value: string, select = vi.fn()) => <QueryClientProvider client={new QueryClient()}><TextSuggestions field="title" value={value} onSelect={select} projectId="project" /></QueryClientProvider>;

it('shows both models and retrieves only independently approved variants', async () => {
  const request = vi.spyOn(service, 'api').mockImplementation(async (path) => path.startsWith('/routing') ? routing as never : path === '/providers' ? providers as never : path.startsWith('/text-suggestions/by-key/') ? result as never : { id: 'id', status: 'queued' } as never);
  const select = vi.fn();
  render(view('Исходник', select));
  fireEvent.click(screen.getByText('Предложить варианты'));
  await screen.findByText(/Проверяющая модель: critic/);
  expect(screen.getByText(/Оба запроса могут быть платными/)).toBeTruthy();
  fireEvent.click(screen.getByText('Сгенерировать'));
  await screen.findByText('Один');
  expect(select).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('Выбрать вариант 2'));
  await waitFor(() => expect(select).toHaveBeenCalledWith('Два'));
  expect(screen.getByText(/тестовый транспорт/)).toBeTruthy();
  expect(request.mock.calls.filter(([path]) => path === '/text-suggestions')).toHaveLength(1);
  const payload = JSON.parse(String(request.mock.calls.find(([p]) => p === '/text-suggestions')?.[1]?.body));
  expect(payload).toMatchObject({ field: 'title', current: 'Исходник', project_id: 'project', count: 3 });
  expect([...Array(localStorage.length)].map((_, i) => localStorage.getItem(localStorage.key(i)!)).join()).not.toContain('Исходник');
});

it('recovers the task after reload without another paid submission and blocks stale application', async () => {
  const request = vi.spyOn(service, 'api').mockImplementation(async (path) => path.startsWith('/routing') ? routing as never : path === '/providers' ? providers as never : path.startsWith('/text-suggestions/by-key/') ? result as never : { id: 'id', status: 'queued' } as never);
  const first = render(view('Исходник'));
  fireEvent.click(screen.getByText('Предложить варианты'));
  await screen.findByText(/Проверяющая модель/);
  fireEvent.click(screen.getByText('Сгенерировать'));
  await screen.findByText('Один');
  first.unmount();
  render(view('Другая'));
  fireEvent.click(screen.getByText('Предложить варианты'));
  await screen.findByText('Один');
  await waitFor(() => expect((screen.getByText('Выбрать вариант 1') as HTMLButtonElement).disabled).toBe(true));
  expect(screen.getByText(/Исходный текст или контекст изменился/)).toBeTruthy();
  expect(request.mock.calls.filter(([path]) => path === '/text-suggestions')).toHaveLength(1);
});

it('does not send overlong user text or context to the service', async () => {
  const request = vi.spyOn(service, 'api').mockImplementation(async (path) => path === '/providers' ? providers as never : routing as never);
  render(view('я'.repeat(8001)));
  fireEvent.click(screen.getByText('Предложить варианты'));
  await screen.findByText(/Проверяющая модель/);
  expect(screen.getByText(/превышает 8000 символов/)).toBeTruthy();
  expect((screen.getByText('Сгенерировать') as HTMLButtonElement).disabled).toBe(true);
  expect(request.mock.calls.some(([path]) => path === '/text-suggestions')).toBe(false);
});

it('blocks applying suggestions after the project context has changed', async () => {
  vi.spyOn(service, 'api').mockImplementation(async (path) => path.startsWith('/routing') ? routing as never : path === '/providers' ? providers as never : path.startsWith('/text-suggestions/by-key/') ? { ...result, context_current: false } as never : { id: 'id', status: 'queued' } as never);
  render(view('Исходник'));
  fireEvent.click(screen.getByText('Предложить варианты'));
  await screen.findByText(/Проверяющая модель/);
  fireEvent.click(screen.getByText('Сгенерировать'));
  await screen.findByText('Один');
  expect((screen.getByText('Выбрать вариант 1') as HTMLButtonElement).disabled).toBe(true);
});

it('keeps the original numbers when the reviewer rejects a variant', async () => {
  const reviewed = { ...result, variants: ['Два'], verdicts: [
    {index: 1, status: 'REJECT', reason: 'Не подходит'},
    {index: 2, status: 'PASS', reason: 'Подходит'},
  ] };
  vi.spyOn(service, 'api').mockImplementation(async (path) => path.startsWith('/routing') ? routing as never : path === '/providers' ? providers as never : path.startsWith('/text-suggestions/by-key/') ? reviewed as never : { id: 'id', status: 'queued' } as never);
  render(view('Исходник'));
  fireEvent.click(screen.getByText('Предложить варианты'));
  await screen.findByText(/Проверяющая модель/);
  fireEvent.click(screen.getByText('Сгенерировать'));
  expect(await screen.findByText('Выбрать вариант 2')).toBeTruthy();
  expect(screen.getByText(/Вариант 1 не подтверждён/)).toBeTruthy();
});

it('does not send a paid request if the recovery key cannot be saved', async () => {
  const request = vi.spyOn(service, 'api').mockImplementation(async (path) => path.startsWith('/routing') ? routing as never : path === '/providers' ? providers as never : { id: 'id', status: 'queued' } as never);
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('storage unavailable'); });
  render(view('Исходник'));
  fireEvent.click(screen.getByText('Предложить варианты'));
  await screen.findByText(/Проверяющая модель/);
  fireEvent.click(screen.getByText('Сгенерировать'));
  expect(screen.getByText(/Не удалось сохранить ключ задачи/)).toBeTruthy();
  expect(request.mock.calls.some(([path]) => path === '/text-suggestions')).toBe(false);
});
