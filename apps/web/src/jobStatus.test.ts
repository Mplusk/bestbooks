import { describe, expect, it } from 'vitest';
import { jobStatus } from './jobStatus';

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
});
