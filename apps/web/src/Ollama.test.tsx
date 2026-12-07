// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { Model, ModelCatalog, Provider, Routing } from './api';
import { OllamaLiteraryProfile } from './OllamaLiteraryProfile';
import { RoutingRoles } from './RoutingRoles';
import { RunOverride } from './RunOverride';
import { AISettings } from './workspace';

const ollama: Provider = {
  id: 'ollama-connection', provider: 'ollama', name: 'Ollama Cloud', enabled: true,
  status: 'ready', last_success_at: null, error: null,
};
const model: Model = {
  id: 'glm-5.3', state: 'available', input_limit: null, output_limit: null, methods: [],
  probes: { 'chatCompletions/structured': { result: 'supported', at: 1 } },
};
const catalog: ModelCatalog = {
  items: [model], next_cursor: null, is_stale: false, status: 'ready', error: null,
  last_success_at: null, last_attempt_at: null,
};

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function mockTransport(handle: (path: string, opts?: RequestInit) => unknown) {
  const request = vi.fn(async (url: string, opts?: RequestInit) => {
    const body = handle(url.slice('/api/v1'.length), opts);
    return body instanceof Response ? body : Response.json(body);
  });
  vi.stubGlobal('fetch', request);
  return request;
}

it('creates an Ollama Cloud connection and probes a catalog model without offering embeddings', async () => {
  let created = false;
  const request = mockTransport((path, opts) => {
    if (path === '/providers' && opts?.method === 'POST') {
      created = true;
      return ollama;
    }
    if (path === '/providers') return { items: created ? [ollama] : [] };
    if (path.startsWith(`/providers/${ollama.id}/models`)) return catalog;
    if (path === `/providers/${ollama.id}/probe`) return { result: 'supported', qualification: 'unverified' };
    return {};
  });
  render(<QueryClientProvider client={new QueryClient()}><AISettings /></QueryClientProvider>);

  await screen.findByText('Подключений пока нет. Редактор доступен без ключей.');
  const secret = screen.getByLabelText('API-ключ');
  fireEvent.change(secret, { target: { value: 'another-provider-key' } });
  fireEvent.change(screen.getByLabelText('Провайдер'), { target: { value: 'ollama' } });
  expect(secret).toHaveProperty('value', '');
  fireEvent.change(secret, { target: { value: 'test-ollama-key' } });
  fireEvent.click(screen.getByRole('button', { name: 'Подключить' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Модели' }));
  expect(secret).toHaveProperty('value', '');
  const create = request.mock.calls.find(([path, opts]) => path === '/api/v1/providers' && opts?.method === 'POST');
  expect(JSON.parse(String(create?.[1]?.body))).toEqual({ provider: 'ollama', name: 'Ollama Cloud', api_key: 'test-ollama-key' });

  fireEvent.click(await screen.findByText('Проверить совместимость'));
  expect(screen.queryByRole('option', { name: 'Эмбеддинги' })).toBeNull();
  fireEvent.change(screen.getByLabelText('Тип проверки'), { target: { value: 'structured' } });
  fireEvent.change(screen.getByLabelText('API', { exact: true }), { target: { value: 'chatCompletions' } });
  fireEvent.click(screen.getByRole('button', { name: 'Проверить модель' }));
  await screen.findByText(/Результат: supported/);
  const probe = request.mock.calls.find(([path]) => path === `/api/v1/providers/${ollama.id}/probe`);
  expect(JSON.parse(String(probe?.[1]?.body))).toEqual({ model: 'glm-5.3', operation: 'structured', family: 'chatCompletions' });
});

it('shows the last model reported by the provider without treating its name as a dated probe', async () => {
  const withResolved: ModelCatalog = { ...catalog, items: [{ ...model, probes: {
    'resolved/chatCompletions': 'glm-5.3',
    'chatCompletions/structured': { result: 'supported', at: 1 },
  } }] };
  mockTransport((path) => {
    if (path === '/providers') return { items: [ollama] };
    if (path.startsWith(`/providers/${ollama.id}/models`)) return withResolved;
    return {};
  });
  render(<QueryClientProvider client={new QueryClient()}><AISettings /></QueryClientProvider>);
  fireEvent.click(await screen.findByRole('button', { name: 'Модели' }));
  fireEvent.click(await screen.findByText('Проверить совместимость'));
  expect(screen.getByText('Модель из последнего ответа (chatCompletions): glm-5.3')).toBeTruthy();
  expect(screen.queryByText(/Invalid Date/)).toBeNull();
});

it('uses the Ollama Chat Completions probe result and saves a manual assignment', async () => {
  const request = mockTransport((path) => {
    if (path === '/projects') return [];
    if (path.startsWith(`/providers/${ollama.id}/models`)) return catalog;
    return {};
  });
  const saved = vi.fn();
  const initial: Routing = {
    preset: 'custom', presets: ['custom'], roles: ['extractor'],
    bindings: { extractor: { connection_id: ollama.id, model: model.id } },
  };
  render(<QueryClientProvider client={new QueryClient()}>
    <RoutingRoles initial={initial} providers={[ollama]} onSaved={saved} />
  </QueryClientProvider>);
  fireEvent.click(screen.getByText('Извлечение фактов', { exact: false, selector: 'summary' }));
  await screen.findByRole('option', { name: 'glm-5.3 · available · supported' });
  fireEvent.change(screen.getByLabelText('API', { exact: true }), { target: { value: 'chatCompletions' } });
  fireEvent.click(screen.getByRole('button', { name: 'Сохранить назначения' }));
  await waitFor(() => expect(saved).toHaveBeenCalledOnce());
  const write = request.mock.calls.find(([path, opts]) => path === '/api/v1/routing' && opts?.method === 'PUT');
  expect(JSON.parse(String(write?.[1]?.body)).bindings.extractor).toMatchObject({
    connection_id: ollama.id, model: model.id, family: 'chatCompletions',
  });
});

it('allows a connected Ollama model as a one-run override', async () => {
  mockTransport((path) => {
    if (path === '/providers') return { items: [ollama] };
    if (path.startsWith(`/providers/${ollama.id}/models`)) return catalog;
    return {};
  });
  const onChange = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}><RunOverride kind="review" onChange={onChange} /></QueryClientProvider>);
  fireEvent.click(screen.getByText('Модель для этого запуска'));
  fireEvent.change(screen.getByLabelText('Роль для запуска'), { target: { value: 'extractor' } });
  await screen.findByRole('option', { name: ollama.name });
  fireEvent.change(screen.getByLabelText('Подключение'), { target: { value: ollama.id } });
  await screen.findByRole('option', { name: /glm-5\.3/ });
  fireEvent.change(screen.getByLabelText('Модель', { exact: true }), { target: { value: model.id } });
  fireEvent.change(screen.getByLabelText('API', { exact: true }), { target: { value: 'chatCompletions' } });
  expect(onChange).toHaveBeenLastCalledWith({ extractor: {
    connection_id: ollama.id, model: model.id, family: 'chatCompletions',
  } }, false);
});

it('opens the role settings in the series specified by the direct link', async () => {
  const routing = { preset: 'custom', presets: ['custom'], roles: [], bindings: {} };
  const request = mockTransport((path) => {
    if (path === '/projects') return [{ id: 'fairy-tales', title: 'Детская сказка' }];
    if (path === '/projects/fairy-tales/books') return [];
    if (path === '/routing' || path.startsWith('/routing?')) return routing;
    if (path === '/providers') return { items: [] };
    return {};
  });
  render(<QueryClientProvider client={new QueryClient()}>
    <AISettings search="?tab=roles&project=fairy-tales" />
  </QueryClientProvider>);
  await screen.findByRole('option', { name: 'Детская сказка' });
  expect(screen.getByLabelText('Серия')).toHaveProperty('value', 'fairy-tales');
  expect(screen.queryByRole('heading', { name: 'Добавить подключение' })).toBeNull();
  expect(request.mock.calls.some(([url]) => url === '/api/v1/routing?project_id=fairy-tales')).toBe(true);
});

it('preselects Ollama Cloud when the connection link specifies the provider', () => {
  mockTransport(path => path === '/providers' ? { items: [] } : {});
  render(<QueryClientProvider client={new QueryClient()}>
    <AISettings search="?provider=ollama" />
  </QueryClientProvider>);
  expect(screen.getByLabelText('Провайдер')).toHaveProperty('value', 'ollama');
  expect(screen.getByLabelText('API-ключ')).toHaveProperty('value', '');
});

const activationUrl = '/api/v1/routing/ollama-literary';
const activateLabel = 'Проверить модели и настроить серию';
const forProbe = [
  { model: 'glm-5.3', available: true, operations: ['text', 'stream', 'structured'], ready: ['text', 'structured'] },
  { model: 'glm-5.3-flash', available: true, operations: ['text', 'structured'], ready: ['text', 'structured'] },
  { model: 'kimi-k3.1-pro', available: true, operations: ['structured'], ready: [] },
  { model: 'deepseek-v4-pro', available: true, operations: ['structured'], ready: ['structured'] },
];

it('probes only missing operations on the selected Ollama connection and applies to the selected series', async () => {
  const second = { ...ollama, id: 'editor-ollama', name: 'Редакторский аккаунт' };
  const request = mockTransport((path, opts) => {
    if (path.startsWith('/routing/ollama-literary?')) return { models: forProbe, independent: true, active: false };
    if (path === `/providers/${second.id}/probe`) return { result: 'supported' };
    if (path === '/routing/ollama-literary' && opts?.method === 'POST') return {};
    return Response.json({ detail: 'Ошибочный запрос теста' }, { status: 400 });
  });
  const onSaved = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}>
    <OllamaLiteraryProfile project="fairy-tales" providers={[ollama, second]} onSaved={onSaved} />
  </QueryClientProvider>);
  const button = screen.getByRole('button', { name: activateLabel });
  await waitFor(() => expect(button).toHaveProperty('disabled', false));
  expect(request.mock.calls.some(([, opts]) => opts?.method === 'POST')).toBe(false);
  fireEvent.change(screen.getByLabelText('Подключение Ollama Cloud'), { target: { value: second.id } });
  await waitFor(() => expect(button).toHaveProperty('disabled', false));
  fireEvent.click(button);
  await screen.findByText('Профиль применён к серии и её книгам.');

  const writes = request.mock.calls.filter(([, opts]) => opts?.method === 'POST');
  const probe = `/api/v1/providers/${second.id}/probe`;
  expect(writes.map(([url, opts]) => [url, JSON.parse(String(opts?.body))])).toEqual([
    [probe, { model: 'glm-5.3', family: 'chatCompletions', operation: 'stream' }],
    [probe, { model: 'kimi-k3.1-pro', family: 'chatCompletions', operation: 'structured' }],
    [activationUrl, { project_id: 'fairy-tales', connection_id: second.id }],
  ]);
  expect(onSaved).toHaveBeenCalledOnce();
});

it.each([
  ['invalid_structured_output', 'ответ не прошёл проверку формата'],
  ['invalid_model_identity', 'Ollama Cloud не подтвердил модель, указанную в запросе.'],
])('does not send an activation request after a rejected %s probe', async (result, message) => {
  const request = mockTransport((path) => {
    if (path.startsWith('/routing/ollama-literary?')) return { models: forProbe, independent: true, active: false };
    if (path === `/providers/${ollama.id}/probe`) return { result };
    return Response.json({ detail: 'Ошибочный запрос теста' }, { status: 400 });
  });
  const onSaved = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}>
    <OllamaLiteraryProfile project="fairy-tales" providers={[ollama]} onSaved={onSaved} />
  </QueryClientProvider>);
  const button = screen.getByRole('button', { name: activateLabel });
  await waitFor(() => expect(button).toHaveProperty('disabled', false));
  fireEvent.click(button);
  expect((await screen.findByRole('alert')).textContent).toBe(`glm-5.3 · ${message}`);
  expect(request.mock.calls.filter(([, opts]) => opts?.method === 'POST')).toHaveLength(1);
  expect(onSaved).not.toHaveBeenCalled();
  expect(screen.queryByText('Профиль применён к серии и её книгам.')).toBeNull();
});

it('preserves the current settings when refreshed Ollama availability cannot be verified', async () => {
  let previewCalls = 0;
  const request = mockTransport((path) => {
    if (path.startsWith('/routing/ollama-literary?') && previewCalls++ === 0) {
      return { models: forProbe, independent: true, active: false };
    }
    return Response.json({ detail: 'Проверка каталога временно недоступна' }, { status: 503 });
  });
  const onSaved = vi.fn();
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <OllamaLiteraryProfile project="fairy-tales" providers={[ollama]} onSaved={onSaved} />
  </QueryClientProvider>);
  const button = screen.getByRole('button', { name: activateLabel });
  await waitFor(() => expect(button).toHaveProperty('disabled', false));
  fireEvent.click(button);
  expect((await screen.findByRole('alert')).textContent).toBe('Проверка каталога временно недоступна');
  expect(request.mock.calls.some(([, opts]) => opts?.method === 'POST')).toBe(false);
  expect(onSaved).not.toHaveBeenCalled();
});

it('shows a server rejection without announcing that the profile was activated', async () => {
  const ready = forProbe.map(model => ({ ...model, ready: model.operations }));
  const request = mockTransport((path) => {
    if (path.startsWith('/routing/ollama-literary?')) return { models: ready, independent: false, active: false };
    return Response.json({ detail: 'Ollama Cloud должен подтвердить четыре разные фактические модели' }, { status: 409 });
  });
  const onSaved = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}>
    <OllamaLiteraryProfile project="fairy-tales" providers={[ollama]} onSaved={onSaved} />
  </QueryClientProvider>);
  const button = screen.getByRole('button', { name: activateLabel });
  await waitFor(() => expect(button).toHaveProperty('disabled', false));
  fireEvent.click(button);
  expect((await screen.findByRole('alert')).textContent).toBe('Ollama Cloud должен подтвердить четыре разные фактические модели');
  expect(request.mock.calls.filter(([, opts]) => opts?.method === 'POST').map(([url]) => url)).toEqual([activationUrl]);
  expect(onSaved).not.toHaveBeenCalled();
  expect(screen.queryByText('Профиль применён к серии и её книгам.')).toBeNull();
});
