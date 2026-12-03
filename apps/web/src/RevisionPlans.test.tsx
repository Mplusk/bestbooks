// @vitest-environment jsdom
import { expect, it, vi, afterEach } from 'vitest';
import { cleanup, render, screen, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { RevisionPlans } from './RevisionPlans';
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
it('requires an explicit reason, submits only the shown plan and reads back its decision', async () => {
  let decision = null as null | { action: string; reason: string; at: string };
  const fetcher = vi.fn(async (_url: string, init: RequestInit) => {
    if (init.method === 'POST') {
      const body = JSON.parse(String(init.body));
      expect(body).toEqual({ snapshot: 's', action: 'approve_plan', reason: 'Проверить голос' });
      decision = { ...body, at: '2026-01-01' };
      return Response.json({ id: 'd' });
    }
    return Response.json([
      {
        snapshot: 's',
        run: 'r',
        title: 'Дом',
        branch: 'Основная',
        current: true,
        reasons: ['Лимит'],
        expected: { a: 'v' },
        rounds: [
          { revision: 'v', targets: ['Имя'], edits: [{ original: 'Кот', replacement: 'Тим' }] },
        ],
        checks: [],
        decision,
      },
    ]);
  });
  vi.stubGlobal('fetch', fetcher);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RevisionPlans path="/plans" />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByText(/Планы существенной/));
  expect(await screen.findByText('Тим')).toBeTruthy();
  const button = screen.getByText('Утвердить план ручной переработки') as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText('Обоснование решения'), {
    target: { value: 'Проверить голос' },
  });
  fireEvent.click(button);
  expect(await screen.findByText(/План утверждён/)).toBeTruthy();
  expect(screen.queryByText('Отклонить план')).toBeNull();
});
