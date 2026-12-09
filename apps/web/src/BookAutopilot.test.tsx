// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BookAutopilot } from './BookAutopilot';

const state = vi.hoisted(() => ({
  calls: [] as Array<{ path: string; method: string; body?: unknown }>,
  autopilots: [] as Array<Record<string, unknown>>,
}));

vi.mock('./api', () => ({
  api: async (path: string, options?: RequestInit) => {
    const method = (options?.method ?? 'GET').toUpperCase();
    const body = options?.body ? JSON.parse(String(options.body)) : undefined;
    state.calls.push({ path, method, body });
    if (path === '/projects/p1/books') return [{ id: 'b1', title: 'Книга 1', description: '' }];
    if (path === '/projects/p1/documents') {
      return [
        { id: 'doc-style', kind: 'style', title: 'Стиль 1', approved_at: '2026-12-08T10:00:00Z' },
        { id: 'doc-plan', kind: 'plan', title: 'План книги', approved_at: '2026-12-08T10:00:00Z' },
      ];
    }
    if (path === '/projects/p1/books/b1/chapters') {
      return [
        { id: 'ch1', title: 'Глава 1', scene_ids: ['s1'] },
        { id: 'ch2', title: 'Глава 2', scene_ids: ['s2'] },
      ];
    }
    if (path === '/settings/policies') {
      if (method === 'PUT') return { version: 2, values: body };
      return {
        version: 1,
        values: {
          mode: 'assisted',
          repair_rounds: 3,
          chapter_audit_interval: 5,
          minor_details: 'allow_after_review',
          lqe_allow_sparse_canon: false,
          autopilot_ignore_minor_warnings: false,
        },
      };
    }
    if (path === '/projects/p1/books/b1/autopilot' && method === 'GET') return state.autopilots;
    if (path === '/projects/p1/books/b1/autopilot' && method === 'POST') {
      const run = {
        id: 'auto-1',
        project_id: 'p1',
        book_id: 'b1',
        status: 'succeeded',
        workflow_mode: body.workflow_mode,
        chapter_ids: ['ch1'],
        cursor: 1,
        completed_chapters: 1,
        total_chapters: 1,
        current_chapter_id: null,
        current_branch_id: null,
        current_campaign_id: null,
        book_audit_id: null,
        export_formats: body.export_formats,
        exported_files: [{ id: 'f1', name: 'autopilot-b1.epub', size: 4096, media_type: 'application/epub+zip' }],
        instructions: body.instructions,
        reason: 'Книга готова и экспортирована.',
        created_at: 1,
        updated_at: 2,
      };
      state.autopilots = [run];
      return run;
    }
    if (path === '/projects/p1/books/b1/scaffold-plan' && method === 'POST') {
      return { chapters: [{ chapter_id: 'ch1' }, { chapter_id: 'ch2' }], created_entities: [{ id: 'e1' }] };
    }
    throw new Error(`Unexpected API call: ${method} ${path}`);
  },
  json: (body: unknown, method = 'POST') => ({ method, body: JSON.stringify(body) }),
}));

afterEach(() => {
  cleanup();
  state.calls = [];
  state.autopilots = [];
});

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/projects/p1/autopilot']}>
        <Routes>
          <Route path="/projects/:id/autopilot" element={<BookAutopilot />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it('enables fast autopilot policy, scaffolds plan, starts whole-book run, and shows EPUB download', async () => {
  renderPage();

  const fastBtn = await screen.findByRole('button', { name: 'Включить профиль быстрого автопилота' });
  fireEvent.click(fastBtn);

  await waitFor(() => {
    const put = state.calls.find((c) => c.path === '/settings/policies' && c.method === 'PUT');
    expect(put?.body).toMatchObject({
      mode: 'autopilot',
      lqe_allow_sparse_canon: true,
      autopilot_ignore_minor_warnings: true,
    });
  });

  fireEvent.click(screen.getByRole('button', { name: 'Нарезать план на главы и сцены' }));
  await screen.findByText(/Структура создана: глав 2/);

  const ch1Box = await screen.findByLabelText(/Глава 1 \(1 сцен\)/);
  fireEvent.click(ch1Box);

  fireEvent.click(screen.getByRole('button', { name: 'Запустить производство книги' }));
  await screen.findByText('Книга готова и экспортирована.');
  const startCall = state.calls.find((c) => c.path === '/projects/p1/books/b1/autopilot' && c.method === 'POST');
  expect((startCall?.body as { chapter_ids?: string[] })?.chapter_ids).toEqual(['ch2']);
  const link = await screen.findByRole('link', { name: 'Скачать autopilot-b1.epub' });
  expect(link.getAttribute('href')).toBe('/api/v1/projects/p1/files/f1');
});
