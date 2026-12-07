/** Labels for persisted job and job-step states. The codes remain unchanged in the API. */
const labels: Record<string, string> = {
  queued: 'В очереди',
  running: 'Выполняется',
  succeeded: 'Завершена',
  failed: 'Ошибка',
  cancelled: 'Отменена',
  pause_requested: 'Приостанавливается',
  cancel_requested: 'Отменяется',
  paused_user: 'Приостановлена',
  paused_provider: 'Приостановлена из-за ошибки модели',
  paused_review: 'Ожидает проверки',
  paused_stale: 'Приостановлена: данные изменились',
  waiting_retry: 'Ожидает повторного запроса',
  waiting_disclosure: 'Проверяется контекст предыдущей сцены',
  unknown_remote_outcome: 'Результат запроса неизвестен',
  deferred: 'Повтор отложен',
  reused: 'Использован прежний результат',
  model_version_changed: 'Версия модели изменилась',
  PASS: 'Проверка пройдена',
  FAIL: 'Есть замечания',
  INCONCLUSIVE: 'Недостаточно данных',
  STALE: 'Результат устарел',
  INCOMPLETE: 'Проверка не завершена',
};

export function jobStatus(status: string): string {
  return labels[status] ?? `Неизвестный статус (${status})`;
}

export function availableJobActions(status: string, error?: string | null, kind?: string, routing?: object): string[] {
  const canRetry = ['failed', 'cancelled', 'unknown_remote_outcome', 'paused_stale', 'paused_provider', 'succeeded'].includes(status)
    || (kind === 'review' && status === 'paused_review');
  const protectedRun = routing && ['scene_pipeline', 'review_reuse', 'batch_draft'].some(marker => Object.hasOwn(routing, marker));
  return [
    ...(['queued', 'running', 'waiting_retry'].includes(status) ? ['pause'] : []),
    ...(['paused_user', 'paused_provider'].includes(status) && !['attempt_budget_exhausted', 'retry_after_unrepresentable'].includes(error || '') ? ['resume'] : []),
    ...(!['cancelled', 'cancel_requested', 'succeeded', 'failed', 'unknown_remote_outcome'].includes(status) ? ['cancel'] : []),
    ...(canRetry && !protectedRun ? ['retry'] : []),
  ];
}
