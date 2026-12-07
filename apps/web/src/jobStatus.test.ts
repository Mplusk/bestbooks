import { describe, expect, it } from 'vitest';
import { availableJobActions, jobStatus } from './jobStatus';

describe('jobStatus', () => {
  it('explains the statuses shown in the task list', () => {
    expect(jobStatus('unknown_remote_outcome')).toBe('Результат запроса неизвестен');
    expect(jobStatus('succeeded')).toBe('Завершена');
    expect(jobStatus('paused_stale')).toBe('Приостановлена: данные изменились');
    expect(jobStatus('waiting_retry')).toBe('Ожидает повторного запроса');
  });

  it('provides a readable fallback for new server statuses', () => {
    expect(jobStatus('future_status')).toBe('Неизвестный статус (future_status)');
  });

  it('only offers commands allowed for the current state', () => {
    expect(availableJobActions('paused_review')).toEqual(['cancel']);
    expect(availableJobActions('paused_review', null, 'review')).toEqual(['cancel', 'retry']);
    expect(availableJobActions('running')).toEqual(['pause', 'cancel']);
    expect(availableJobActions('unknown_remote_outcome')).toEqual(['retry']);
    expect(availableJobActions('cancel_requested')).toEqual([]);
    expect(availableJobActions('paused_provider', 'attempt_budget_exhausted')).toEqual(['cancel', 'retry']);
    expect(availableJobActions('succeeded')).toEqual(['retry']);
  });

  it('keeps continuation available without offering a second protected run', () => {
    const routing = {scene_pipeline: 'local-preflight-v1'};
    expect(availableJobActions('paused_provider', null, 'review', routing)).toEqual(['resume', 'cancel']);
    expect(availableJobActions('unknown_remote_outcome', null, 'review', routing)).toEqual([]);
    expect(availableJobActions('succeeded', null, 'review', {review_reuse: {}})).toEqual([]);
    expect(availableJobActions('paused_review', null, 'review', {batch_draft: {}})).toEqual(['cancel']);
  });
});
