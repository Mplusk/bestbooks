// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { EditorialSettings } from './EditorialSettings';

const fixtures = vi.hoisted(() => ({ rounds: 5, calls: [] as Array<{ path: string; options?: RequestInit }> }));
vi.mock('./Qualification', () => ({ Qualification: () => null }));
vi.mock('./api', () => ({
  api: async (path: string, options?: RequestInit) => {
    fixtures.calls.push({ path, options });
    if (path === '/settings/policies') return { version: 1, values: { mode: 'manual', repair_rounds: fixtures.rounds, chapter_audit_interval: 1, minor_details: 'propose' } };
    if (path === '/settings/technical-limits') return { version: 1, values: {} };
    if (path === '/settings/prompts') return { version: 1, values: {} };
    throw new Error('Unexpected request');
  },
  json: (body: unknown, method: string) => ({ method, body: JSON.stringify(body) }),
}));
afterEach(() => { cleanup(); fixtures.calls = []; });

it('explains and displays the effective limit for legacy settings without saving automatically', async () => {
  fixtures.rounds = 5;
  render(<QueryClientProvider client={new QueryClient()}><EditorialSettings /></QueryClientProvider>);
  const field = await screen.findByRole('spinbutton', { name: 'Максимум этапов редактора за запуск' }) as HTMLInputElement;
  expect(field.value).toBe('3');
  expect(field.max).toBe('3');
  expect(screen.getByText(/Ранее было сохранено значение 5/)).toBeTruthy();
  expect(screen.getByText(/новый запуск получает отдельный предел/)).toBeTruthy();
  expect(fixtures.calls.some((c) => c.options?.method === 'PUT')).toBe(false);
});

it('preserves smaller configured limits', async () => {
  fixtures.rounds = 1;
  render(<QueryClientProvider client={new QueryClient()}><EditorialSettings /></QueryClientProvider>);
  const field = await screen.findByRole('spinbutton', { name: 'Максимум этапов редактора за запуск' }) as HTMLInputElement;
  expect(field.value).toBe('1');
  expect(screen.queryByText(/Ранее было сохранено значение/)).toBeNull();
});


it('allows 1M context and 128000 output token budgets', async () => {
  render(<QueryClientProvider client={new QueryClient()}><EditorialSettings /></QueryClientProvider>);
  const ctx = await screen.findByRole('spinbutton', { name: 'Контекст, токенов' }) as HTMLInputElement;
  expect(ctx.max).toBe('1048576');
  for (const name of ['Токенов ответа писателя', 'Токенов ответа проверяющего']) {
    const field = await screen.findByRole('spinbutton', { name }) as HTMLInputElement;
    expect(field.max).toBe('128000');
  }
});
