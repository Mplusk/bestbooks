// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { LiteraryHistory } from './LiteraryHistory';
import { api } from './api';
vi.mock('./api', () => ({ api: vi.fn() }));
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});
it('keeps missing scores explicit and offers the exact fragment for comparison', async () => {
  const base = '/projects/p/books/b';
  vi.mocked(api).mockResolvedValue([
    {
      id: 'r',
      title: 'Письмо',
      scene_id: 's',
      current: 'v',
      created_at: 1,
      revision_id: 'v',
      status: 'succeeded',
      scores: [],
      decisions: [],
      changes: [
        {
          before: 'v',
          after: null,
          before_score: { total: 91 },
          after_score: null,
          fragments: [],
          regressions: [],
        },
      ],
      issues: [
        {
          id: 'i',
          criterion: 'style',
          severity: 'LOW',
          quote: 'Слова героя',
          recommendation: 'Сравнить интонацию',
          revision_id: 'v',
          status: 'OPEN',
          confidence: null,
          start: 3,
          end: 14,
        },
      ],
    },
  ]);
  const client = new QueryClient();
  render(
    <QueryClientProvider client={client}>
      <LiteraryHistory project="p" base={base} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByText('История оценок и решения автора'));
  expect(await screen.findByText(/После · нет оценки/)).toBeTruthy();
  expect(screen.getByText(/100 означает, что вычетов нет/)).toBeTruthy();
  expect(screen.getByText(/уверенность не указана/)).toBeTruthy();
  expect(screen.getByText('Слова героя').tagName).toBe('MARK');
  expect(screen.getByText('JSON').getAttribute('href')).toBe('/api/v1' + base + '/lqe/report?format=json');
  fireEvent.change(screen.getByLabelText('Статус замечания'), { target: { value: 'FIXED' } });
  expect(screen.queryByText('Слова героя')).toBeNull();
  client.clear();
});
