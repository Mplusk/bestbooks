// @vitest-environment jsdom
import { it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';
import { QueryClientProvider, QueryClient } from '@tanstack/react-query';
import { TextRu } from './TextRu';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
it('requires fresh consent and sends only the exact fingerprint to the private API', async () => {
  const state = {
    enabled: true,
    required: false,
    eligible: true,
    can_submit: true,
    fingerprint: 'snapshot',
    characters: 250,
    scene_count: 2,
    history: [],
  };
  const fetcher = vi.fn(
    async (_url: string, _options?: RequestInit) =>
      new Response(JSON.stringify(state), { headers: { 'content-type': 'application/json' } }),
  );
  vi.stubGlobal('fetch', fetcher);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <TextRu base="/projects/p/books/b" />
    </QueryClientProvider>,
  );
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('Поиск совпадений через Text.ru'));
  const send = await screen.findByRole('button', { name: 'Отправить книгу в Text.ru' });
  fireEvent.click(send);
  expect(fetcher).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('checkbox'));
  fireEvent.click(send);
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  const [url, opts] = fetcher.mock.calls[1];
  expect(url).toBe('/api/v1/projects/p/books/b/lqe/text-ru');
  expect(JSON.parse(String(opts?.body))).toEqual({
    send_to: 'Text.ru',
    fingerprint: 'snapshot',
    previous_id: null,
  });
  expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(false);
});
