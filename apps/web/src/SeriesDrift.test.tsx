// @vitest-environment jsdom
import { expect, it, vi, afterEach } from 'vitest';
import { cleanup, render, screen, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { SeriesDrift, movement } from './SeriesDrift';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
it('breaks trends on gaps, reversals and ties at display precision', () => {
  expect(movement([1, 2, 3, 4, 3, 2, null, 1, 2, 2.01, 3])).toEqual([
    0, 0, 2, 3, 0, -2, 0, 0, 0, 0, 0,
  ]);
});
it('loads only on demand, compares to a chosen baseline, and excludes partial books', async () => {
  const books = ['Лес', 'Дом', 'Сад', 'Луг'].map((title, order) => ({
    id: String(order),
    title,
    order,
  }));
  const fetcher = vi.fn(async (url: string) => {
    const id = url.split('/').at(-2)!;
    const scene = {
      book_id: id,
      project_id: 'p',
      revision_id: 'v',
      text: 'Слово '.repeat(Number(id) + 1),
    };
    return new Response(JSON.stringify(id === '3' ? [scene, { ...scene, text: '' }] : [scene]), {
      headers: { 'Content-Type': 'application/json' },
    });
  });
  vi.stubGlobal('fetch', fetcher);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <SeriesDrift project="p" books={books} />
    </QueryClientProvider>,
  );
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: /между книгами/ }));
  expect(await screen.findByText('Слов на фразу · рост от «Лес» до «Сад»')).toBeTruthy();
  expect(screen.getByText('3 (+2)')).toBeTruthy();
  expect(screen.getByText('Нужен текст всех сцен')).toBeTruthy();
  fireEvent.change(screen.getByLabelText(/Сравнить с книгой/), { target: { value: '2' } });
  expect(screen.getByText('1 (-2)')).toBeTruthy();
  expect(fetcher).toHaveBeenCalledTimes(4);
});
