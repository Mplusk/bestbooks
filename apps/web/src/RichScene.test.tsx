// @vitest-environment jsdom
import { expect, it, vi, afterEach } from 'vitest';
import { cleanup, render, screen, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { RichScene } from './RichScene';
vi.mock('./SceneScope', () => ({ SceneScope: () => null }));
vi.mock('./StyleMetrics', () => ({ StyleMetrics: () => null }));
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
it.each([200, 409])('accepts only a chosen final main report and respects response %s', async (status) => {
  const initial = {
    id: 's',
    project_id: 'p',
    book_id: 'b',
    title: 'Утро',
    order: 1,
    text: 'Утро.',
    document: null,
    revision_id: 'v',
    accepted_revision_id: null,
    status: 'draft',
  };
  const pass = {
    id: 'selected',
    revision_id: 'v',
    status: 'PASS',
    coverage: { kind: 'final_validation' },
    issues: [],
    created_at: '2026-01-01',
  };
  const reports = [
    { ...pass, id: 'later', status: 'INCONCLUSIVE' },
    { ...pass, id: 'old', revision_id: 'old' },
    {
      ...pass,
      id: 'branch',
      coverage: { ...pass.coverage, branch_id: 'branch' },
    },
    {
      ...pass,
      id: 'partial',
      coverage: { ...pass.coverage, not_run: ['style'] },
    },
    { ...pass, id: 'local', coverage: {} },
    pass,
  ];
  const writes: unknown[] = [];
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    if (init.method === 'POST') writes.push([url, JSON.parse(String(init.body))]);
    if (url.endsWith('/branches')) return Response.json([{ is_main: true, canon_head_id: 'head' }]);
    if (url.endsWith('/checks')) return Response.json(reports);
    if (url.endsWith('/accept'))
      return Response.json(
        status === 409
          ? { detail: 'STALE_VALIDATION' }
          : { ...initial, status: 'accepted', accepted_revision_id: 'v' },
        { status },
      );
    return Response.json([]);
  });
  render(
    <MemoryRouter>
      <QueryClientProvider client={new QueryClient()}>
        <RichScene projectId="p" initial={initial} />
      </QueryClientProvider>
    </MemoryRouter>,
  );
  const button = await screen.findByText('Принять сцену по этому отчёту');
  fireEvent.click(button.closest('details')!.querySelector('summary')!);
  fireEvent.click(button);
  expect(await screen.findByText(status === 409 ? /STALE_VALIDATION/ : /Сцена принята/)).toBeTruthy();
  expect(writes).toEqual([
    [
      '/api/v1/projects/p/scenes/s/accept',
      {
        expected_revision_id: 'v',
        expected_canon_head_id: 'head',
        check_id: 'selected',
      },
    ],
  ]);
});
