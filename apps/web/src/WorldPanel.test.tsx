// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { WorldPanel } from './WorldPanel';
import { worldCalendar, worldKind, worldLayer, worldPredicate } from './worldLabels';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('explains an empty world without creating cards or events', async () => {
  const fetcher = vi.fn(async (url: string, _init?: RequestInit) => new Response(
    JSON.stringify(url.includes('world-state') ? { items: [], uncertain: [] } : []),
    { headers: { 'content-type': 'application/json' } },
  ));
  vi.stubGlobal('fetch', fetcher);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <WorldPanel projectId="p" />
  </QueryClientProvider>);
  expect(await screen.findByText(/Карточек пока нет/)).toBeTruthy();
  expect(screen.getByText(/Сначала создайте карточку мира/)).toBeTruthy();
  expect(screen.getByText(/На этот момент нет зарегистрированного состояния/)).toBeTruthy();
  expect(fetcher.mock.calls.every(([, options]) => !options || !(options as RequestInit).method || (options as RequestInit).method === 'GET')).toBe(true);
});

it('translates known world terms and preserves unknown data', () => {
  expect(worldKind('character')).toBe('Персонаж');
  expect(worldPredicate('location')).toBe('Местоположение');
  expect(worldLayer('reality')).toBe('Действительность');
  expect(worldCalendar('story')).toBe('Основной календарь');
  expect(worldPredicate('future_term')).toBe('future_term');
});
