// @vitest-environment jsdom
import { expect, it, vi, afterEach } from 'vitest';
import { cleanup, render, screen, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ChapterDashboard, chapterRow, rhythm } from './ChapterDashboard';
const c = { id: 'c', title: 'Река', scene_ids: ['a', 'b'] };
const scenes = [
  { id: 'a', revision_id: 'v1', text: 'Тихо.' },
  { id: 'b', revision_id: 'v2', text: '— Ты здесь?' },
];
const source = new Map(scenes.map((s) => [s.id, s]));
const data = {
  scenes: scenes.map((s) => ({ scene_id: s.id, revision_id: s.revision_id })),
  reports: [
    {
      current: true,
      admission_confirmed: true,
      status: 'PASS',
      model: 'fixture',
      report: {
        quality: { scores: { style: 98 }, total: 97, blockers: [], evidence: [] },
        output: {
          transitions: [
            {
              left_revision_id: 'v1',
              right_revision_id: 'v2',
              status: 'PASS',
              reason: 'Смена места объяснена',
            },
          ],
        },
      },
    },
  ],
};
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
it('counts actual Russian prose, short samples, and a moving vocabulary window', () => {
  expect(rhythm('— Уходи?!\nТихо.')).toEqual({
    length: 2,
    mean: 1,
    speech: 50,
    diversity: null,
    expressive: 50,
  });
  expect(rhythm('...')).toBeNull();
  expect(rhythm('Да '.repeat(50) + 'нет')?.diversity).toBe(3);
});
it('withholds old scores and never counts missing or mismatched transitions as passed', () => {
  expect(chapterRow(c, source, data).passed).toBe(true);
  const legacy = structuredClone(data);
  legacy.reports[0].admission_confirmed = false;
  expect(chapterRow(c, source, legacy).passed).toBe(false);
  expect(chapterRow(c, source, legacy).status).toBe('Проверка не подтверждена');
  expect(chapterRow(c, source, data, true).quality).toBeUndefined();
  expect(chapterRow({ ...c, scene_ids: ['b', 'a'] }, source, data).quality).toBeUndefined();
  const old = structuredClone(data);
  old.reports[0].current = false;
  expect(chapterRow(c, source, old).quality).toBeUndefined();
  const bad = structuredClone(data);
  bad.reports[0].report.output.transitions[0].right_revision_id = 'older';
  expect(chapterRow(c, source, bad).passed).toBe(false);
  bad.reports[0].report.output.transitions = [];
  expect(chapterRow(c, source, bad).passed).toBe(false);
  const resolved = structuredClone(data);
  resolved.reports[0].status = 'FAIL';
  (resolved.reports[0].report.quality.blockers as string[]).push('original finding');
  expect(chapterRow(c, source, resolved).passed).toBe(true);
  expect(chapterRow(c, source, resolved).status).toBe('Подтверждена после разбора замечаний');
  resolved.reports[0].admission_confirmed = false;
  expect(chapterRow(c, source, resolved).passed).toBe(false);
});
it('opens the overview on demand, shows evidence, and navigates to the selected chapter', async () => {
  const fetcher = vi.fn(
    async () => new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } }),
  );
  vi.stubGlobal('fetch', fetcher);
  const select = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ChapterDashboard
        base="/projects/p"
        book="b"
        chapters={[c]}
        scenes={scenes}
        refresh={async () => {}}
        select={select}
      />
    </QueryClientProvider>,
  );
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: /изменение стиля/ }));
  expect(await screen.findByText(/Прошли проверку 1 из 1/)).toBeTruthy();
  expect(screen.getByText('fixture')).toBeTruthy();
  expect(screen.getByText('98')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Река' }));
  expect(select).toHaveBeenCalledWith('c');
});
