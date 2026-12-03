import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { api, type Job } from './api';
const labels: Record<string, string> = {
  succeeded: 'завершена',
  failed: 'ошибка',
  paused_review: 'ожидает проверки',
  paused_provider: 'недоступен провайдер',
  paused_stale: 'источники изменились',
  unknown_remote_outcome: 'результат неизвестен',
  cancelled: 'отменена',
  waiting_retry: 'ожидает повторного запроса',
};
const kinds: Record<string, string> = {
  write: 'Написание или редактура', review: 'Проверка канона и стиля',
  quality: 'Литературная оценка', compare: 'Сравнение правки', plan: 'Планирование',
  summarize: 'Краткое содержание', concept: 'Концепция серии', outline: 'План серии',
};
export function RecentActivity() {
  const query = useQuery({
    queryKey: ['jobs', 'activity'],
    queryFn: () => api<{ items: Job[] }>('/jobs'),
    refetchInterval: 10000,
  });
  const items = query.data?.items.filter((j) => labels[j.status]).slice(0, 3) ?? [];
  return (
    <details className="activity">
      <summary>
        События задач{' '}
        {items.length > 0 && <span aria-label={`${items.length} последних событий`}>{items.length}</span>}
      </summary>
      <div aria-live="polite">
        {query.error ? (
          <p>Не удалось обновить события.</p>
        ) : items.length ? (
          items.map((j) => (
            <p key={j.id}>
              <Link to={'/runs?' + new URLSearchParams({ ...(j.project_id ? { project: j.project_id } : {}), run: j.id }).toString() + '#task-details'}>
                {kinds[j.kind] || 'Задача ИИ'}{j.scene_title ? ` · ${j.scene_title}` : ''}: {labels[j.status]}
              </Link>
              {j.status === 'waiting_retry' &&
                j.next_attempt_at &&
                ` · после ${new Date(j.next_attempt_at).toLocaleString('ru-RU')}`}
              {j.error && ' · подробности в задаче'}
            </p>
          ))
        ) : (
          <p>Пока нет завершённых задач.</p>
        )}
      </div>
      <Link to="/runs">Открыть задачи</Link>
    </details>
  );
}
