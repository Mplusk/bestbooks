// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { ScenePage } from './workspace';

// RichScene intentionally initializes its editable draft only once per mount.
vi.mock('./RichScene', async () => {
  const React = await import('react');
  return { RichScene: ({ initial }: { initial: { revision_id: string; text: string } }) => {
    const [revision] = React.useState(initial.revision_id);
    const [text, setText] = React.useState(initial.text);
    return <section data-testid="scene-editor"><span>{revision}</span>
      <input aria-label="Черновик" value={text} onChange={event => setText(event.target.value)} />
    </section>;
  }};
});

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const old = { id: 's', project_id: 'p', book_id: 'b', title: 'Сцена', order: 0,
  text: 'Старый текст', document: null, revision_id: 'old', accepted_revision_id: null, status: 'draft' };
const latest = { ...old, text: 'Новый текст', revision_id: 'new' };
function renderPage(client: QueryClient) {
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/projects/p/scenes/s']}>
    <Routes><Route path="/projects/:id/scenes/:sceneId" element={<ScenePage />} /></Routes>
  </MemoryRouter></QueryClientProvider>);
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

it('waits for the fresh scene before mounting an editor when an old cache entry exists', async () => {
  const request = deferred<Response>();
  vi.stubGlobal('fetch', vi.fn(() => request.promise));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(['scene', 'p', 's'], old);
  renderPage(client);
  await waitFor(() => expect(fetch).toHaveBeenCalled());
  expect(screen.queryByTestId('scene-editor')).toBeNull();
  await act(async () => request.resolve(Response.json(latest)));
  expect(await screen.findByText('new')).toBeTruthy();
  expect((screen.getByLabelText('Черновик') as HTMLInputElement).value).toBe('Новый текст');
});

it('keeps an existing dirty editor mounted during a later background refetch', async () => {
  const next = deferred<Response>();
  const fetcher = vi.fn().mockResolvedValueOnce(Response.json(latest)).mockImplementationOnce(() => next.promise);
  vi.stubGlobal('fetch', fetcher);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  renderPage(client);
  await screen.findByText('new');
  fireEvent.change(screen.getByLabelText('Черновик'), { target: { value: 'Моя правка' } });
  let refetch!: Promise<unknown>;
  act(() => { refetch = client.refetchQueries({ queryKey: ['scene', 'p', 's'] }); });
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  expect((screen.getByLabelText('Черновик') as HTMLInputElement).value).toBe('Моя правка');
  await act(async () => { next.resolve(Response.json({ ...latest, revision_id: 'other' })); await refetch; });
  expect((screen.getByLabelText('Черновик') as HTMLInputElement).value).toBe('Моя правка');
  expect(screen.getByText('new')).toBeTruthy();
});

it('retains the unsaved draft if a later background refetch fails', async () => {
  const next = deferred<Response>();
  const fetcher = vi.fn().mockResolvedValueOnce(Response.json(latest)).mockImplementationOnce(() => next.promise);
  vi.stubGlobal('fetch', fetcher);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  renderPage(client);
  await screen.findByText('new');
  fireEvent.change(screen.getByLabelText('Черновик'), { target: { value: 'Моя правка' } });
  let refetch!: Promise<unknown>;
  act(() => { refetch = client.refetchQueries({ queryKey: ['scene', 'p', 's'] }); });
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  await act(async () => { next.resolve(Response.json({ detail: 'temporary error' }, { status: 503 })); await refetch; });
  expect((screen.getByLabelText('Черновик') as HTMLInputElement).value).toBe('Моя правка');
  expect(screen.getByText('new')).toBeTruthy();
});
