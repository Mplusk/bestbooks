// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { RecentActivity } from './RecentActivity';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
it('shows a pending retry and its scheduled time', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          items: [
            {
              id: 'run',
              kind: 'write',
              stage: 'writer',
              status: 'waiting_retry',
              created_at: '2026-12-03T00:00:00Z',
              next_attempt_at: '2026-12-03T00:05:00Z',
              error: 'rate_limit',
            },
          ],
        }),
        { status: 200 },
      ),
    ),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <RecentActivity />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect((await screen.findByText(/ожидает повторного запроса/)).textContent).toContain('после');
});
