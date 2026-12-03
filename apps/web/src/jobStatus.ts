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
  unknown_remote_outcome: 'Результат запроса неизвестен',
  deferred: 'Повтор отложен',
  reused: 'Использован прежний результат',
};

export function jobStatus(status: string): string {
  return labels[status] ?? `Неизвестный статус (${status})`;
}
