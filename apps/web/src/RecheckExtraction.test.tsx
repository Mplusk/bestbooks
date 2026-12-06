// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { RecheckExtraction } from './RecheckExtraction';
import { api, type Job } from './api';
vi.mock('./api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./api')>()),
  api: vi.fn(),
}));
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});
const step = {
  role: 'extractor',
  status: 'reused',
  origin_run_id: 'original',
  target_revision_id: 'rev',
  extraction: { ids: ['f'] },
};
const job: Job = {
  id: 'latest',
  project_id: 'p',
  scene_id: 's',
  kind: 'review',
  status: 'paused_review',
  stage: 'done',
  created_at: '',
  error: null,
  steps: [step],
};
it('pins the original extraction and revision, keeps retries idempotent and opens the new review', async () => {
  vi.mocked(api).mockRejectedValueOnce(new Error('Проверка недоступна')).mockResolvedValueOnce({ id: 'new' });
  const queued = vi.fn();
  render(<RecheckExtraction job={job} onQueued={queued} />);
  fireEvent.click(screen.getByText('Проверить заново с этим извлечением'));
  await screen.findByText('Проверка недоступна');
  fireEvent.click(screen.getByText('Проверить заново с этим извлечением'));
  await waitFor(() => expect(queued).toHaveBeenCalledWith('new'));
  const first = vi.mocked(api).mock.calls[0];
  expect(first[0]).toBe('/jobs');
  expect(JSON.parse(String(first[1]?.body))).toEqual({
    kind: 'review',
    project_id: 'p',
    scene_id: 's',
    reuse_extraction_run_id: 'original',
    reuse_expected_revision_id: 'rev',
  });
  expect(new Headers(first[1]?.headers).get('Idempotency-Key')).toBeTruthy();
  expect(vi.mocked(api).mock.calls[1]).toEqual(first);
});
it('hides the action on branches and incomplete evidence', () => {
  const view = render(<RecheckExtraction job={{ ...job, branch_id: 'other' }} onQueued={vi.fn()} />);
  expect(screen.queryByRole('button')).toBeNull();
  view.rerender(
    <RecheckExtraction
      job={{ ...job, steps: [{ ...step, extraction: { ids: [], rejected: ['invalid'] } }] }}
      onQueued={vi.fn()}
    />,
  );
  expect(screen.queryByRole('button')).toBeNull();
});
it('explains why story events cannot yet reuse extraction and never submits a retry', () => {
  render(<RecheckExtraction job={{ ...job, steps: [{ ...step, output: { facts: [{ predicate: 'story_event' }] } }] }} onQueued={vi.fn()} />);
  expect(screen.getByText(/доказательства пока нельзя безопасно перенести/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Проверить заново с этим извлечением' })).toBeNull();
  expect(vi.mocked(api)).not.toHaveBeenCalled();
});
it('does not offer reuse when any earlier provider result is unknown', () => {
  render(<RecheckExtraction job={{ ...job, steps: [step, { role: 'style_reviewer', status: 'failed', error: 'unknown_remote_outcome' }] }} onQueued={vi.fn()} />);
  expect(screen.getByText(/Результат предыдущего обращения неизвестен/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Проверить заново с этим извлечением' })).toBeNull();
  expect(vi.mocked(api)).not.toHaveBeenCalled();
});
