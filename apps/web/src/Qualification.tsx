import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';

type Result = {
  id?: string;
  status: string;
  reason?: string;
  completed?: number;
  total?: number;
  metrics?: { precision?: number; recall?: number; inconclusive_rate?: number };
};

const labels: Record<string, string> = {
  unverified: 'Профиль ещё не проверен',
  pending: 'Оценка в очереди',
  running: 'Идёт оценка',
  qualified: 'Порог качества достигнут',
  experimental: 'Экспериментальный профиль',
  unavailable: 'Оценка остановлена',
};

export function Qualification({ projectId, bookId }: { projectId?: string; bookId?: string }) {
  const client = useQueryClient();
  const key = ['qualification', projectId ?? '', bookId ?? ''];
  const params = new URLSearchParams();
  if (projectId) params.set('project_id', projectId);
  if (bookId) params.set('book_id', bookId);
  const query = useQuery({
    queryKey: key,
    queryFn: () => api<Result>('/qualifications/current?' + params),
    refetchInterval: (q) => (['running', 'pending'].includes(q.state.data?.status ?? '') ? 5000 : false),
  });
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const data = query.data;
  async function start() {
    setBusy(true);
    setError('');
    try {
      const result = await api<Result>('/qualifications', json({ project_id: projectId, book_id: bookId }));
      client.setQueryData(key, result);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось начать оценку');
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="panel">
      <h2>Оценка редакционного профиля</h2>
      <p>
        Модели проверят 30 отложенных примеров и 20 контрольных сцен. Каждый пример пройдёт извлечение фактов
        и две независимые по роли проверки.
      </p>
      {data && (
        <p role="status">
          {labels[data.status] || data.status}
          {data.total ? ' · ' + data.completed + ' из ' + data.total : ''}
        </p>
      )}
      {data?.reason && <p className="muted">{data.reason}</p>}
      {data?.metrics?.precision != null && (
        <p>
          Точность {Math.round(100 * data.metrics.precision)}% · Полнота{' '}
          {Math.round(100 * (data.metrics.recall ?? 0))}%
        </p>
      )}
      {data?.id && (
        <a href={'/api/v1/qualifications/' + data.id} target="_blank" rel="noreferrer">
          Полный отчёт с цитатами
        </a>
      )}
      {(error || query.isError) && (
        <p className="error" role="alert">
          {error || 'Не удалось загрузить состояние профиля'}
        </p>
      )}
      <button
        className="button"
        disabled={busy || !!data?.reason || ['pending', 'running'].includes(data?.status ?? '')}
        onClick={() => void start()}
      >
        Запустить оценку через подключённые API
      </button>
    </section>
  );
}
