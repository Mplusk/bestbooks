// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { BatchScenes } from './BatchScenes';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
it('confirms pinned quality checks and retries only unconfirmed submissions with their original key', async () => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(
      Response.json({ bindings: { final_reviewer: { model: 'judge' }, linguist: { model: 'grammar' }, writer: { model: 'different-verifier' } } }),
    )
    .mockResolvedValueOnce(Response.json({ id: 'job1' }))
    .mockRejectedValueOnce(new Error('Ответ потерян'))
    .mockResolvedValueOnce(Response.json({ id: 'job2' }));
  vi.stubGlobal('fetch', fetch);
  const scenes = ['a', 'b', 'empty'].map((id) => ({
    id,
    title: id,
    text: id === 'empty' ? '' : id,
    revision_id: 'version-' + id,
    status: 'draft',
  }));
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <BatchScenes project="p" book="book" scenes={scenes} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByText('Проверить несколько сцен'));
  fireEvent.change(screen.getByLabelText('Вид проверки'), { target: { value: 'quality' } });
  fireEvent.click(screen.getByText('Выбрать все с текстом'));
  fireEvent.change(screen.getByLabelText('Общие указания'), { target: { value: 'Общее' } });
  fireEvent.change(screen.getByLabelText('Указания для «b»'), { target: { value: 'Особое' } });
  fireEvent.click(screen.getByText('Проверить параметры (2)'));
  expect(screen.getByText('version-b')).toBeTruthy();
  await screen.findByText(/Плановых вызовов ИИ — 6/);
  expect(screen.getByText(/Дополнительная независимая оценка/).textContent).toContain('different-verifier');
  expect(fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText('Подтвердить и запустить'));
  await screen.findByText('Ответ потерян');
  fireEvent.click(screen.getByText('Повторить неподтверждённые'));
  await waitFor(() => expect(screen.getByText(/job2/)).toBeTruthy());
  expect(fetch).toHaveBeenCalledTimes(4);
  const requests = fetch.mock.calls.slice(1);
  expect(requests.map(([url]) => url)).toEqual(Array(3).fill('/api/v1/jobs'));
  expect(JSON.parse(requests[0][1].body).instructions).toBe('Общее');
  expect(JSON.parse(requests[1][1].body)).toEqual({
    project_id: 'p',
    scene_id: 'b',
    expected_book_id: 'book',
    expected_revision_id: 'version-b',
    kind: 'quality',
    instructions: 'Общее\n\nОсобое',
  });
  const keys = requests.map(([, init]) => init.headers.get('Idempotency-Key'));
  expect(keys[0]).toBeTruthy();
  expect(keys[0]).not.toBe(keys[1]);
  expect(keys[1]).toBe(keys[2]);
});
