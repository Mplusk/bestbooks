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

it.each(['extractor', 'series_auditor'])('validates, sets and clears output limits for %s', async (role) => {
  const request = vi.spyOn(api, 'api').mockResolvedValue([]);
  const saved = vi.fn();
  const target = { connection_id: 'c', model: 'm', output_limit: 1024 };
  const fallback = { ...target, model: 'other', reasons: ['model_unavailable'] };
  const initial = {
    preset: 'custom',
    presets: ['custom'],
    roles: [role],
    bindings: { [role]: { ...target, fallbacks: [fallback] } },
  };
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RoutingRoles initial={initial} providers={[]} onSaved={saved} />
    </QueryClientProvider>,
  );
  const [primary, reserve] = screen.getAllByLabelText(/Лимит ответа/);
  const save = screen.getByText('Сохранить назначения');
  fireEvent.change(reserve, { target: { value: '128001' } });
  fireEvent.click(save);
  expect(screen.getByRole('alert').textContent).toContain('целое число');
  expect(saved).not.toHaveBeenCalled();
  fireEvent.change(primary, { target: { value: '128000' } });
  fireEvent.change(reserve, { target: { value: '' } });
  fireEvent.click(save);
  await waitFor(() => expect(saved).toHaveBeenCalledOnce());
  const options = request.mock.calls.find(([path]) => path === '/routing')?.[1];
  expect(JSON.parse(String(options?.body)).bindings[role]).toEqual({
    ...target,
    output_limit: 128000,
    fallbacks: [{ ...fallback, output_limit: null }],
  });
});

it('can skip an inherited specialist for one book and restore inheritance', async () => {
  const target = { connection_id: 'c', model: 'm', fallbacks: [] };
  const initial: api.Routing = {
    preset: 'custom',
    presets: ['custom'],
    roles: ['plot_expert', 'continuity_reviewer'],
    bindings: { plot_expert: target, continuity_reviewer: target },
    sources: { plot_expert: 'series', continuity_reviewer: 'workspace' },
  };
  let routing = initial;
  const changes: string[][] = [];
  vi.spyOn(api, 'api').mockImplementation(async (path, options) => {
    if (path === '/projects') return [{ id: 'series', title: 'Серия' }] as never;
    if (path === '/projects/series/books') return [{ id: 'book', title: 'Книга' }] as never;
    if (path === '/routing?project_id=series&book_id=book') return routing as never;
    if (path === '/routing') {
      const body = JSON.parse(String(options?.body));
      expect(body.book_id).toBe('book');
      expect(body.bindings).toEqual({});
      changes.push(body.disabled_specialists);
      routing = {
        ...initial,
        version: changes.length,
        disabled_specialists: body.disabled_specialists,
        bindings: body.disabled_specialists.length ? { continuity_reviewer: target } : initial.bindings,
      };
      return routing as never;
    }
    return initial as never;
  });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RoutingRoles initial={initial} providers={[]} onSaved={() => {}} initialProject="series" />
    </QueryClientProvider>,
  );
  await screen.findByRole('option', { name: 'Книга' });
  fireEvent.change(screen.getByLabelText('Книга'), { target: { value: 'book' } });
  fireEvent.click(await screen.findByText('Сюжет и причинность', { exact: false, selector: 'summary' }));
  const label = 'Пропустить дополнительную проверку для этой книги';
  fireEvent.click(screen.getByLabelText(label));
  fireEvent.click(screen.getByText('Сохранить назначения'));
  await waitFor(() => expect(changes).toEqual([['plot_expert']]));
  fireEvent.click(await screen.findByText('Сюжет и причинность', { exact: false, selector: 'summary' }));
  expect((screen.getByLabelText(label) as HTMLInputElement).checked).toBe(true);
  fireEvent.click(screen.getByLabelText(label));
  fireEvent.click(screen.getByText('Сохранить назначения'));
  await waitFor(() => expect(changes).toEqual([['plot_expert'], []]));
});
