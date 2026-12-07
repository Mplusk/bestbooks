// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { RichScene } from './RichScene';

vi.mock('./SceneScope', () => ({ SceneScope: () => null }));
vi.mock('./StyleMetrics', () => ({ StyleMetrics: () => null }));
vi.mock('./SceneReports', () => ({ SceneReports: () => null }));
vi.mock('./RevisionSignals', () => ({ RevisionSignals: () => null }));
vi.mock('@tiptap/react', async () => {
  const React = await import('react');
  type Doc = { type: string; content: { type: string; content: { type: string; text: string }[] }[] };
  type FakeEditor = { value: Doc; getJSON(): Doc; edit(text: string): void; state: unknown; isActive(): boolean };
  return {
    useEditor: (options: { content: Doc; onUpdate: (value: { editor: FakeEditor }) => void }) => {
      const ref = React.useRef<FakeEditor | null>(null);
      if (!ref.current) {
        const editor: FakeEditor = {
          value: options.content, getJSON() { return this.value; },
          edit(text) { this.value = { type: 'doc', content: [{ type: 'paragraph',
            content: [{ type: 'text', text }] }] }; options.onUpdate({ editor: this }); },
          state: { selection: { from: 0, to: 0 }, doc: { textBetween: () => '' } }, isActive: () => false,
        };
        ref.current = editor;
      }
      return ref.current;
    },
    EditorContent: ({ editor }: { editor: FakeEditor | null }) => <textarea aria-label="Текст сцены"
      value={editor?.getJSON().content[0]?.content?.[0]?.text ?? ''}
      onChange={event => editor?.edit(event.target.value)} />,
  };
});

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const initial = { id: 's', project_id: 'p', book_id: 'b', title: 'Сцена', order: 0,
  text: 'Текст', document: null, revision_id: 'v0', accepted_revision_id: null, status: 'draft' };
const wrapper = (child: React.ReactNode) => <MemoryRouter>
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    {child}
  </QueryClientProvider></MemoryRouter>;

it('serializes a manual save with the pending autosave', async () => {
  let finish!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { finish = resolve; });
  const writes: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn((_url: string, init?: RequestInit) => {
    if (init?.method === 'PUT') { writes.push(JSON.parse(String(init.body))); return pending; }
    return Promise.resolve(Response.json([]));
  }));
  render(wrapper(<RichScene projectId="p" initial={initial} />));
  fireEvent.change(screen.getByLabelText('Текст сцены'), { target: { value: 'Новый текст' } });
  await waitFor(() => expect(writes).toHaveLength(1), { timeout: 2000 });
  // Ctrl+S is accepted even while a request is pending; it must not send a second PUT.
  fireEvent.keyDown(window, { key: 's', ctrlKey: true });
  expect(writes).toHaveLength(1);
  await act(async () => finish(Response.json({ ...initial, text: 'Новый текст', revision_id: 'v1' })));
  await screen.findByText(/Сохранено/);
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({ text: 'Новый текст', expected_revision_id: 'v0' });
  expect(screen.queryByText('Конфликт версий')).toBeNull();
});

it('keeps a genuine conflict between two editors and preserves the second draft', async () => {
  let revision = 'v0';
  const writes: string[] = [];
  vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
    if (init?.method === 'PUT') {
      const body = JSON.parse(String(init.body));
      writes.push(body.expected_revision_id);
      if (body.expected_revision_id !== revision) return Promise.resolve(Response.json({ detail: 'conflict' }, { status: 409 }));
      revision = 'v1';
      return Promise.resolve(Response.json({ ...initial, text: body.text, revision_id: revision }));
    }
    if (url.endsWith('/scenes/s')) return Promise.resolve(Response.json({ ...initial, text: 'Первый', revision_id: revision }));
    return Promise.resolve(Response.json([]));
  }));
  const first = render(wrapper(<RichScene projectId="p" initial={initial} />));
  const second = render(wrapper(<RichScene projectId="p" initial={initial} />));
  fireEvent.change(within(first.container).getByLabelText('Текст сцены'), { target: { value: 'Первый' } });
  fireEvent.change(within(second.container).getByLabelText('Текст сцены'), { target: { value: 'Второй' } });
  fireEvent.click(within(first.container).getByRole('button', { name: 'Сохранить' }));
  await waitFor(() => expect(revision).toBe('v1'));
  fireEvent.click(within(second.container).getByRole('button', { name: 'Сохранить' }));
  expect(await within(second.container).findByText('Конфликт версий')).toBeTruthy();
  expect((within(second.container).getByLabelText('Текст сцены') as HTMLTextAreaElement).value).toBe('Второй');
  expect(writes).toEqual(['v0', 'v0']);
});
