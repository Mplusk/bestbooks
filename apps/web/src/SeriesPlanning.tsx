import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api, json } from './api';
import { TextSuggestions } from './TextSuggestions';
import { jobStatus } from './jobStatus';
import { Link } from 'react-router-dom';

type Run = { id: string; kind: string; status: string; error?: string };
export function SeriesPlanning({ projectId }: { projectId: string }) {
  const [brief, setBrief] = useState(''),
    [kind, setKind] = useState('concept'),
    [message, setMessage] = useState(''),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false);
  const runs = useQuery({
    queryKey: ['series-planning', projectId],
    queryFn: () => api<{ items: Run[] }>('/jobs?project_id=' + projectId),
    refetchInterval: 5000,
  });
  return (
    <section className="panel">
      <h2>Разработка серии</h2>
      <p>Архитектор предложит замысел и арки книг. Планировщик развернёт утверждённые решения в план глав.</p>
      <p>Запуск обращается к назначенным моделям и может быть платным. Предложение потребуется отдельно рассмотреть перед сохранением.</p>
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setMessage('');
          setError('');
          try {
            await api('/jobs', {
              ...json({ project_id: projectId, kind, instructions: brief }),
              headers: { 'Idempotency-Key': crypto.randomUUID() },
            });
            setMessage('Задание добавлено. Результат появится в черновиках документов.');
            await runs.refetch();
          } catch (e) {
            setError(e instanceof Error ? e.message : 'Не удалось запустить планирование');
          } finally {
            setBusy(false);
          }
        }}
      >
        <label>
          Предложение
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="concept">Концепция и арки книг</option>
            <option value="outline">План серии и глав</option>
          </select>
        </label>
        <label>
          Указания авторa
          <textarea maxLength={8000} value={brief} onChange={(e) => setBrief(e.target.value)} rows={3} />
        </label>
        <TextSuggestions projectId={projectId} field="Указания для планирования серии" value={brief} onSelect={setBrief} context={kind} />
        <button className="button" disabled={busy}>
          {busy ? 'Отправляем задачу…' : 'Подготовить предложение'}
        </button>
      </form>
      {message && <p role="status">{message}</p>}
      {error && <p role="alert" className="error">{error}</p>}
      {runs.isLoading && <p role="status">Загружаем задачи планирования…</p>}
      {runs.error && <p role="alert">Не удалось загрузить задачи планирования. <button type="button" className="button" onClick={() => void runs.refetch()}>Повторить загрузку</button></p>}
      {runs.data && !runs.data.items.some((r) => ['concept', 'outline'].includes(r.kind)) && <p>Задач планирования пока нет.</p>}
      {runs.data?.items
        .filter((r) => ['concept', 'outline'].includes(r.kind))
        .slice(0, 4)
        .map((r) => (
          <div className="document-row" key={r.id}>
            <p>{r.kind === 'concept' ? 'Концепция' : 'План серии'} · {jobStatus(r.status)}</p>
            {r.error && <p>{r.error}</p>}
            <Link className="plain-link" to={'/runs?project=' + encodeURIComponent(projectId) + '&run=' + encodeURIComponent(r.id) + '#task-details'}>Открыть задачу и результат →</Link>
          </div>
        ))}
    </section>
  );
}
