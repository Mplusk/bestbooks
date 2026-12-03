// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { Documents } from './Documents';
vi.mock('./StyleCards', () => ({ StyleCards: () => null }));
vi.mock('./SeriesPlanning', () => ({ SeriesPlanning: () => null }));
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
const draft = {
  id: 'a',
  kind: 'plan',
  title: 'Один заголовок',
  content: 'Первая строка\nВторая строка',
  created_at: '2026-01-01',
  approved_at: null,
};
const other = { ...draft, id: 'b', content: 'Другой план' };
async function setup(documents: Array<typeof draft & {origin?: string}> = [draft, other], open = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const fetch = vi.fn().mockResolvedValueOnce(Response.json(documents));
  vi.stubGlobal('fetch', fetch);
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/p']}>
        <Routes>
          <Route path="/:id" element={<Documents />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const buttons = await screen.findAllByText('Утвердить');
  if (open) fireEvent.click(buttons[0]);
  return { client, fetch };
}
it('previews the exact draft, cancels without writing, and approves once even during a pending request', async () => {
  const { fetch } = await setup();
  const preview = screen.getByRole('region', { name: /Подтверждение документа/ });
  expect(preview.textContent).toContain(draft.content);
  expect(within(preview).queryByText(other.content)).toBeNull();
  fireEvent.click(screen.getByText('Отмена'));
  expect(fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getAllByText('Утвердить')[0]);
  const saved = { ...draft, approved_at: '2026-01-02' };
  fetch.mockResolvedValueOnce(Response.json(saved)).mockResolvedValueOnce(Response.json([saved, other]));
  fireEvent.click(screen.getByText('Утвердить эту версию'));
  expect(screen.getByText('Утверждение…').hasAttribute('disabled')).toBe(true);
  expect(fetch.mock.calls[1][0]).toBe('/api/v1/projects/p/documents/a/approve');
  expect(fetch.mock.calls[1][1].method).toBe('POST');
  expect(await screen.findByText(/Утверждён/)).toBeTruthy();
  expect(screen.getAllByText('Утвердить')).toHaveLength(1);
});
it('keeps errors visible and blocks a preview whose content changed on refresh', async () => {
  const { client, fetch } = await setup();
  fetch.mockResolvedValueOnce(Response.json({ detail: 'Конфликт версии' }, { status: 409 }));
  fireEvent.click(screen.getByText('Утвердить эту версию'));
  expect((await screen.findByRole('alert')).textContent).toContain('Конфликт версии');
  act(() => {
    client.setQueryData(['documents', 'p'], [{ ...draft, content: 'Обновлённый план' }, other]);
  });
  expect(await screen.findByText(/Документ изменился/)).toBeTruthy();
  fireEvent.click(screen.getByText('Утвердить эту версию'));
  expect(fetch).toHaveBeenCalledTimes(2);
  fireEvent.click(screen.getByText('Отмена'));
  expect(screen.getByText('Обновлённый план')).toBeTruthy();
});
it('warns before approving a document whose origin is unknown', async () => {
  await setup([{ ...draft, origin: 'unknown' }, other]);
  expect(screen.getByText(/Происхождение документа неизвестно/)).toBeTruthy();
});
it('explains why an unverified AI document cannot be approved', async () => {
  await setup([{ ...draft, origin: 'ai_unverified' }, other], false);
  expect(await screen.findByText(/создан ИИ без подтверждённой/)).toBeTruthy();
  expect(screen.getAllByText('Утвердить')[0].hasAttribute('disabled')).toBe(true);
});
