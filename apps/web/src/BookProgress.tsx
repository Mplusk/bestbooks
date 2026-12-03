import { useQuery } from '@tanstack/react-query';
import { useEffect, useRef } from 'react';
import { Link } from 'react-router-dom';
import { api } from './api';

type Column = 'empty' | 'needs_check' | 'action' | 'in_progress' | 'ready';
type Progress = {
  project_id: string;
  book_id: string;
  book_title: string;
  readiness: 'READY' | 'BLOCKED' | 'UNKNOWN';
  blockers: string[];
  limitations: string[];
  scenes: { scene_id: string; title: string; revision_id: string | null; accepted_revision_id: string | null;
    column: Column; reason: string; run_id: string | null; run_status: string | null }[];
  chapters: { chapter_id: string; title: string; status: 'ready' | 'needs_check'; reason: string }[];
  audit_current: boolean;
};
const columns: { id: Column; title: string; empty: string }[] = [
  { id: 'empty', title: 'Нет текста', empty: 'Все сцены с текстом' },
  { id: 'needs_check', title: 'Нужна проверка', empty: 'Нет сцен для проверки' },
  { id: 'in_progress', title: 'В работе', empty: 'Нет выполняющихся задач' },
  { id: 'action', title: 'Нужно внимание', empty: 'Нет сцен в этой колонке' },
  { id: 'ready', title: 'Сцены приняты', empty: 'Принятых сцен пока нет' },
];

export function BookProgress({ projectId, bookId, onSettled }: { projectId: string; bookId: string; onSettled?: () => void }) {
  const base = `/projects/${encodeURIComponent(projectId)}`;
  const query = useQuery({
    queryKey: ['book-progress', projectId, bookId],
    queryFn: () => api<Progress>(`${base}/books/${encodeURIComponent(bookId)}/progress`),
    refetchInterval: 15000,
    retry: false,
  });
  const data = query.data;
  const settled = useRef(onSettled);
  settled.current = onSettled;
  useEffect(() => {
    if (data || query.error) queueMicrotask(() => settled.current?.());
  }, [data, query.error]);
  return <section className="book-progress panel" id="book-progress" aria-label="Работа над книгой">
    <div className="section-head">
      <div><h2>Работа над книгой</h2><p>{data?.book_title || 'Загружаем состояние книги…'}</p></div>
      <button type="button" className="button" onClick={() => void query.refetch()} disabled={query.isFetching}>
        {query.isFetching ? 'Обновляем…' : 'Обновить'}
      </button>
    </div>
    {query.isLoading && <p role="status">Проверяем сцены и готовность книги…</p>}
    {query.error && <p role="alert">Не удалось загрузить состояние книги. Попробуйте обновить.</p>}
    {data && <>
      <div className="book-progress-summary" role="status">
        <strong>{data.readiness === 'READY' ? 'Проверки готовности пройдены' : data.readiness === 'BLOCKED' ? 'Книга ещё не готова к выпуску' : 'Готовность пока неизвестна'}</strong>
        <p>Принято и проверено сцен {data.scenes.filter(s => s.column === 'ready').length} из {data.scenes.length}. Статусы отражают текущие версии и проверки.</p>
        {data.blockers.length > 0 && <><p>Осталось сделать</p><ul>{data.blockers.map((b, i) => <li key={i}>{b}</li>)}</ul></>}
        {data.limitations.length > 0 && <details><summary>Что не удалось проверить</summary><ul>{data.limitations.map((b, i) => <li key={i}>{b}</li>)}</ul></details>}
        <div className="book-progress-links">
          <Link to={`${base}/chapters`}>Главы и последовательная работа</Link>
          <Link to={`/runs?project=${encodeURIComponent(projectId)}`}>Открыть задачи ИИ</Link>
          <a href={`${base}?book=${encodeURIComponent(bookId)}#book-release`}>Аудит и выпуск</a>
        </div>
      </div>
      {data.scenes.length === 0 ? <p>Добавьте книгу и первую сцену, чтобы начать работу.</p> :
        <div className="book-progress-board" aria-label="Этапы работы со сценами">
          {columns.map(col => {
            const scenes = data.scenes.filter(s => s.column === col.id);
            return <section key={col.id} className="book-progress-column" aria-label={col.title}>
              <h3>{col.title} <span>{scenes.length}</span></h3>
              {scenes.length ? <ul>{scenes.map(scene => <li key={scene.scene_id}>
                <strong>{scene.title}</strong><p>{scene.reason}</p>
                {scene.run_status === 'unknown_remote_outcome' && <p>Неизвестно, завершил ли провайдер запрос и был ли он тарифицирован.</p>}
                <Link to={`${base}/scenes/${encodeURIComponent(scene.scene_id)}`}>Открыть сцену</Link>
                {scene.column === 'needs_check' && <Link to={`/runs?project=${encodeURIComponent(projectId)}&book=${encodeURIComponent(bookId)}&scene=${encodeURIComponent(scene.scene_id)}&kind=review#task-start`}>Перейти к проверке</Link>}
                {scene.run_id && <Link to={`/runs?project=${encodeURIComponent(projectId)}&run=${encodeURIComponent(scene.run_id)}#task-details`}>Открыть задачу</Link>}
              </li>)}</ul> : <p className="muted">{col.empty}</p>}
            </section>;
          })}
        </div>}
      {data.chapters.some(c => c.status !== 'ready') && <details><summary>Главы, которым нужна проверка</summary>
        <ul>{data.chapters.filter(c => c.status !== 'ready').map(c => <li key={c.chapter_id}>{c.title} · {c.reason}</li>)}</ul>
        <Link to={`${base}/chapters`}>Перейти к главам</Link>
      </details>}
      <p className="muted">Доска не запускает задачи и не меняет текст или канон.</p>
    </>}
  </section>;
}
