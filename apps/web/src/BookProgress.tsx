import { useQuery } from '@tanstack/react-query';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { ArrowUpRight, RefreshCw } from 'lucide-react';
import { api } from './api';
import { jobStatus } from './jobStatus';
import { BookTriage } from './BookTriage';
import { SemanticAutoCarryHistory } from './SemanticAutoCarryHistory';

type Column = 'empty' | 'needs_check' | 'action' | 'in_progress' | 'ready';
type Progress = {
  project_id: string;
  book_id: string;
  book_title: string;
  readiness: 'READY' | 'BLOCKED' | 'UNKNOWN';
  blockers: string[];
  limitations: string[];
  scenes: { scene_id: string; title: string; revision_id: string | null; accepted_revision_id: string | null;
    column: Column; reason: string; run_id: string | null; run_status: string | null; check_kind?: 'review' | 'quality' | null }[];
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

export function BookProgress({ projectId, bookId, onSettled, bookPicker }: {
  projectId: string; bookId: string; onSettled?: () => void; bookPicker?: ReactNode;
}) {
  const base = `/projects/${encodeURIComponent(projectId)}`;
  const query = useQuery({
    queryKey: ['book-progress', projectId, bookId],
    queryFn: () => api<Progress>(`${base}/books/${encodeURIComponent(bookId)}/progress`),
    refetchInterval: 15000,
    retry: false,
  });
  const data = query.data;
  const [filter, setFilter] = useState<Column | 'all'>('all');
  const [decisionsOpen, setDecisionsOpen] = useState(false);
  const scoped = new URLSearchParams({ project: projectId, book: bookId });
  const settled = useRef(onSettled);
  settled.current = onSettled;
  useEffect(() => {
    if (data || query.error) queueMicrotask(() => settled.current?.());
  }, [data, query.error]);
  const ready = data?.scenes.filter(scene => scene.column === 'ready').length ?? 0;
  return <section className="book-progress" id="book-progress" aria-label="Работа над книгой">
    <div className="book-progress-header">
      <div><h2>Работа над книгой</h2>{data && !bookPicker && <p>{data.book_title}</p>}</div>
      <div className="board-controls">
        {bookPicker}
        <button type="button" className="button" onClick={() => void query.refetch()} disabled={query.isFetching}>
          <RefreshCw size={15} aria-hidden="true" />
          {query.isFetching ? 'Обновляем…' : 'Обновить'}
        </button>
      </div>
    </div>
    <SemanticAutoCarryHistory projectId={projectId} bookId={bookId} />
    {query.isLoading && <p role="status">Проверяем сцены и готовность книги…</p>}
    {query.error && <p className="error" role="alert">{data
      ? 'Не удалось обновить доску. Показаны последние полученные данные.'
      : 'Не удалось загрузить состояние книги. Попробуйте обновить.'}</p>}
    {data && <>
      {!query.error && <div className="book-progress-summary">
        <div className="board-overview">
          <div className="board-readiness" data-state={data.readiness}>
            {data.readiness === 'READY' ? 'Проверки готовности пройдены' : data.readiness === 'BLOCKED' ? 'Книга ещё не готова к выпуску' : 'Готовность пока неизвестна'}
          </div>
          <div className="board-progress-meter">
            <label>Принято и проверено сцен <strong>{ready} из {data.scenes.length}</strong>
              <progress max={Math.max(1, data.scenes.length)} value={ready} />
            </label>
          </div>
        </div>
        {data.blockers.length > 0 && <details><summary>Что мешает выпуску ({data.blockers.length})</summary><ul>{data.blockers.map((b, i) => <li key={i}>{b}</li>)}</ul></details>}
        {data.limitations.length > 0 && <details><summary>Что не удалось проверить</summary><ul>{data.limitations.map((b, i) => <li key={i}>{b}</li>)}</ul></details>}
      </div>}
      <div className="decision-center">
        <button type="button" className="button" aria-expanded={decisionsOpen}
          aria-controls={decisionsOpen ? 'book-decision-center' : undefined} onClick={() => setDecisionsOpen(value => !value)}>
          Центр решений · сцен требуют внимания: {data.scenes.filter(scene => scene.column === 'action').length}{query.error ? ' (последние данные)' : ''}
        </button>
        {decisionsOpen && <section id="book-decision-center" aria-label="Центр решений">
          <p>Сцены, для которых доска сообщает о необходимости разбора. Подробные цитаты, причины и доступные действия находятся в задаче или отчёте сцены.</p>
          {query.error && <p role="status">Данные не обновились. Перед решением повторите загрузку доски.</p>}
          {data.scenes.some(scene => scene.column === 'action') ? <ul>
            {data.scenes.filter(scene => scene.column === 'action').map(scene => <li key={scene.scene_id}>
              <strong>{scene.title}</strong>
              <p>{scene.reason}</p>
              {scene.run_status && <p>Состояние задачи: {jobStatus(scene.run_status)}</p>}
              {scene.run_status === 'unknown_remote_outcome' && <p>Неизвестно, завершил ли провайдер запрос и был ли он тарифицирован. Проверьте результат у провайдера перед повторной отправкой.</p>}
              <div className="board-card-actions">
                {scene.run_id && <Link to={`/runs?${scoped}&run=${encodeURIComponent(scene.run_id)}#task-details`}>Разобрать задачу</Link>}
                <Link to={`${base}/scenes/${encodeURIComponent(scene.scene_id)}`}>Открыть отчёты сцены</Link>
              </div>
            </li>)}
          </ul> : <p>На доске нет сцен, требующих внимания. Это не означает, что книга готова к выпуску.</p>}
          <p className="muted">Проверки глав, общий аудит и выпуск книги показаны отдельно ниже. Решения здесь не принимаются автоматически.</p>
          <BookTriage key={projectId + '/' + bookId} projectId={projectId} bookId={bookId} />
        </section>}
      </div>
      {data.scenes.length === 0 ? <p className="board-empty">Добавьте первую сцену в разделе «Сцены» ниже.</p> : <>
        <div className="board-filters" role="group" aria-label="Фильтр этапов">
          <button type="button" aria-pressed={filter === 'all'} onClick={() => setFilter('all')}>Все этапы</button>
          {columns.map(col => <button key={col.id} type="button" aria-pressed={filter === col.id} onClick={() => setFilter(col.id)}>
            {col.title} <span>{data.scenes.filter(scene => scene.column === col.id).length}</span>
          </button>)}
        </div>
        <div className="book-progress-board" data-filtered={filter !== 'all'} aria-label="Этапы работы со сценами">
          {columns.filter(col => filter === 'all' || filter === col.id).map(col => {
            const scenes = data.scenes.filter(s => s.column === col.id);
            return <section key={col.id} className="book-progress-column" data-stage={col.id} data-empty={!scenes.length} aria-label={col.title}>
              <h3>{col.title} <span>{scenes.length}</span></h3>
              {scenes.length ? <ul>{scenes.map(scene => {
                const sceneUrl = `${base}/scenes/${encodeURIComponent(scene.scene_id)}`;
                const taskUrl = scene.run_id ? `/runs?${scoped}&run=${encodeURIComponent(scene.run_id)}#task-details` : null;
                const reviewUrl = `/runs?${scoped}&scene=${encodeURIComponent(scene.scene_id)}&kind=${scene.check_kind ?? 'review'}#task-start`;
                const taskFirst = !!taskUrl && (col.id === 'action' || col.id === 'in_progress');
                const primary = col.id === 'needs_check' && scene.check_kind !== null
                  ? { url: reviewUrl, label: scene.check_kind === 'quality' ? 'К литературной оценке' : 'Перейти к проверке' }
                  : taskFirst && taskUrl ? { url: taskUrl, label: 'Открыть задачу' }
                  : { url: sceneUrl, label: 'Открыть сцену' };
                return <li key={scene.scene_id}>
                  <strong className="board-card-title">{scene.title}</strong>
                  {scene.run_status && (col.id === 'action' || col.id === 'in_progress') && <span className="board-card-status">{jobStatus(scene.run_status)}</span>}
                  {col.id !== 'ready' && col.id !== 'empty' && <p>{scene.reason}</p>}
                  {scene.run_status === 'unknown_remote_outcome' && <p>Неизвестно, завершил ли провайдер запрос и был ли он тарифицирован.</p>}
                  <div className="board-card-actions">
                    <Link className="board-card-primary" to={primary.url}>{primary.label}<ArrowUpRight size={14} aria-hidden="true" /></Link>
                    {primary.url !== sceneUrl && <Link to={sceneUrl}>Открыть сцену</Link>}
                    {taskUrl && primary.url !== taskUrl && <Link to={taskUrl}>Открыть задачу</Link>}
                  </div>
                </li>;
              })}</ul> : <p className="board-column-empty">{col.empty}</p>}
            </section>;
          })}
        </div>
      </>}
      {data.chapters.some(c => c.status !== 'ready') && <details><summary>Главы, которым нужна проверка</summary>
        <ul>{data.chapters.filter(c => c.status !== 'ready').map(c => <li key={c.chapter_id}>{c.title} · {c.reason}</li>)}</ul>
        <Link to={`${base}/chapters`}>Перейти к главам</Link>
      </details>}
      <div className="book-progress-links">
        <Link to={`${base}/chapters`}>Главы и последовательная работа</Link>
        <a href={`${base}?book=${encodeURIComponent(bookId)}#book-release`}>Аудит и выпуск</a>
      </div>
    </>}
  </section>;
}
