// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { WorldObservations, validateBatch } from './WorldObservations';
const fact = {
  fact_id: 'fact',
  subject: 'Анна',
  predicate: 'location',
  value: 'Сад',
  quote: 'Анна вошла в сад.',
  mode: 'event' as const,
  entities: [{ id: 'hero', name: 'Анна', kind: 'character' }],
  blocked: null,
};
const source = {
  revision_id: 'rev',
  snapshot: 'digest',
  at: '3',
  calendar_id: 'story',
  layer: 'reality',
  rows: [fact, { ...fact, fact_id: 'other', blocked: 'Нужен разбор' }],
};
const row = {
  fact_id: 'fact',
  entity_id: 'hero',
  mode: 'anchor',
  at: '9007199254740993',
  reason: 'По плану',
};
const batch = { expected_revision_id: 'rev', snapshot: 'digest', rows: [row] };
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
it('requires the exact snapshot, entity, allowed action, reason, quote and signed time', () => {
  expect(validateBatch(source, batch).rows[0]).toEqual({ ...row, quote: fact.quote });
  for (const patch of [
    { entity_id: 'other' },
    { fact_id: 'other' },
    { quote: 'сад' },
    { at: 1 },
    { at: '9223372036854775808' },
    { reason: ' ' },
    { mode: 'other' },
    { extra: true },
  ]) {
    expect(() => validateBatch(source, { ...batch, rows: [{ ...row, ...patch }] })).toThrow();
  }
  expect(() => validateBatch(source, { ...batch, snapshot: 'old' })).toThrow();
  expect(() => validateBatch(source, { ...batch, rows: [row, row] })).toThrow();
  expect(() =>
    validateBatch(
      { ...source, rows: [{ ...fact, mode: 'anchor' }] },
      { ...batch, rows: [{ ...row, mode: 'event' }] },
    ),
  ).toThrow();
});
it.each([false, true])(
  'does not save before explicit confirmation, JSON mode %s',
  async (importing) => {
    const fetcher = vi.fn(
      async (_url: string, init?: RequestInit) =>
        new Response(
          JSON.stringify(init?.method === 'POST' ? { registered: 1, events: 0, anchors: 1 } : source),
          { headers: { 'content-type': 'application/json' } },
        ),
    );
    vi.stubGlobal('fetch', fetcher);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <WorldObservations project="p" scene="s" run="r" />
      </QueryClientProvider>,
    );
    expect(fetcher).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('Разобрать события и время по цитатам'));
    await screen.findByText('Нужен разбор');
    expect(screen.getAllByText('Анна вошла в сад.').length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Анна · Местоположение · Сад/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Карточка · Анна · Персонаж/).length).toBeGreaterThan(0);
    if (importing) {
      fireEvent.click(screen.getByLabelText(/Вставить редакторский/));
      fireEvent.change(screen.getByLabelText('Черновик решений JSON'), {
        target: { value: JSON.stringify(batch) },
      });
    } else {
      fireEvent.click(screen.getByLabelText('Включить утверждение 1'));
      fireEvent.change(screen.getByLabelText('Вид записи'), { target: { value: 'anchor' } });
      fireEvent.change(screen.getByLabelText('Общая отметка времени'), { target: { value: row.at } });
      fireEvent.change(screen.getByLabelText('Общее основание'), { target: { value: row.reason } });
    }
    fireEvent.click(screen.getByText('Проверить и показать перед записью'));
    expect(await screen.findByText(/Предпросмотр/)).toBeTruthy();
    expect(fetcher).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByText('Зарегистрировать показанные записи'));
    await screen.findByText(/Зарегистрировано утверждений/);
    const [url, init] = fetcher.mock.calls[1];
    expect(url).toBe('/api/v1/projects/p/scenes/s/reviews/r/world-observations');
    expect(JSON.parse(String(init?.body))).toEqual({
      ...batch,
      rows: [{ ...row, quote: fact.quote }],
    });
  },
);
it('requires separate confirmation and sends the previous state shown for each transition', async () => {
  const previous = { reference: 'old', predicate: 'location', value: 'Дом', at: '2' };
  const data = { ...source, rows: [{ ...fact, mode: 'anchor', previous }] };
  const fetcher = vi.fn(
    async (_url: string, init?: RequestInit) =>
      new Response(
        JSON.stringify(init?.method === 'POST' ? { registered: 1, events: 1, anchors: 1 } : data),
        { headers: { 'content-type': 'application/json' } },
      ),
  );
  vi.stubGlobal('fetch', fetcher);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <WorldObservations project="p" scene="s" run="r" />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByText('Разобрать события и время по цитатам'));
  fireEvent.click(await screen.findByLabelText('Включить утверждение 1'));
  fireEvent.change(screen.getByLabelText('Вид записи'), { target: { value: 'transition' } });
  fireEvent.change(screen.getByLabelText('Общая отметка времени'), { target: { value: row.at } });
  fireEvent.change(screen.getByLabelText('Общее основание'), { target: { value: row.reason } });
  fireEvent.click(screen.getByText('Проверить и показать перед записью'));
  const submit = await screen.findByText('Зарегистрировать показанные записи');
  expect(screen.getByText(/Переход от Местоположение/)).toBeTruthy();
  fireEvent.click(submit);
  expect(fetcher).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByLabelText(/Подтверждаю каждый переход/));
  fireEvent.click(submit);
  await screen.findByText(/Зарегистрировано утверждений/);
  expect(JSON.parse(String(fetcher.mock.calls[1][1]?.body)).rows[0]).toEqual({
    ...row,
    mode: 'transition',
    quote: fact.quote,
    expected_prior: previous,
    confirm_transition: true,
  });
});
