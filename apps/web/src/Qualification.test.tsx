// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Qualification } from './Qualification';

const fixture = vi.hoisted(() => ({
  response: {
    id: 'qual-1',
    status: 'experimental',
    completed: 40,
    total: 50,
    metrics: {
      precision: 0.833,
      recall: 0.75,
      category_accuracy: 0.9,
      inconclusive_rate: 0.15,
      false_positive_rate: 0.05,
      reason: 'incomplete_extraction',
    },
  },
}));

vi.mock('./api', () => ({
  api: async () => fixture.response,
  json: (body: unknown, method = 'POST') => ({ method, body: JSON.stringify(body) }),
}));

afterEach(() => {
  cleanup();
});

it('displays inconclusive rate, false positive rate, thresholds, and stop reason', async () => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <Qualification projectId="p1" bookId="b1" />
    </QueryClientProvider>,
  );

  await screen.findByText(/Экспериментальный профиль · 40 из 50/);
  expect(
    screen.getByText(/Точность 83% · Полнота 75% · Неопределённых 15% · Ложных срабатываний 5% · Категории 90%/),
  ).toBeTruthy();
  expect(screen.getByText(/Причина: incomplete_extraction/)).toBeTruthy();
  expect(screen.getByText(/≤ 10% ложных срабатываний и ≤ 4% неопределённых исходов/)).toBeTruthy();
  const reportLink = screen.getByRole('link', { name: 'Полный отчёт с цитатами' });
  expect(reportLink.getAttribute('href')).toBe('/api/v1/qualifications/qual-1');
});
