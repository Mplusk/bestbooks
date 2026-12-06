import { useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { api } from './api';

type TriageItem = { level: string; source: string | null; description: string | null; code: string | null;
  quote: string | null; quote_state: string; quote_truncated: boolean };
type TriageScene = { scene_id: string; title: string; revision_id: string | null; run_id: string | null;
  report_state: string; items: TriageItem[]; items_truncated: boolean };
type TriagePage = { project_id: string; book_id: string; scenes: TriageScene[];
  next_after: string | null; limitations: string[] };

const record = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
const nullableString = (value: unknown) => value === null || typeof value === 'string';
function isPage(value: unknown, projectId: string, bookId: string): value is TriagePage {
  if (!record(value) || value.project_id !== projectId || value.book_id !== bookId
    || !nullableString(value.next_after) || !Array.isArray(value.limitations)
    || !value.limitations.every((item: unknown) => typeof item === 'string') || !Array.isArray(value.scenes)) return false;
  return value.scenes.every((scene: unknown) => record(scene) && typeof scene.scene_id === 'string'
    && typeof scene.title === 'string' && nullableString(scene.revision_id) && nullableString(scene.run_id)
    && typeof scene.report_state === 'string' && typeof scene.items_truncated === 'boolean'
    && Array.isArray(scene.items) && scene.items.every((item: unknown) => record(item)
      && typeof item.level === 'string' && nullableString(item.source) && nullableString(item.code)
      && nullableString(item.description) && nullableString(item.quote) && typeof item.quote_state === 'string'
      && typeof item.quote_truncated === 'boolean'));
}

function Findings({ items }: { items: TriageItem[] }) {
  const groups = [
    { key: 'hard', title: 'Требуется проверка', items: items.filter(item => item.level === 'hard') },
    { key: 'soft', title: 'Предупреждения', items: items.filter(item => item.level === 'soft') },
    { key: 'unknown', title: 'Уровень не распознан', items: items.filter(item => item.level !== 'hard' && item.level !== 'soft') },
  ];
  return <>{groups.filter(group => group.items.length > 0).map(group => <section key={group.key}>
    <h5>{group.title} · показано: {group.items.length}</h5>
    <ul>{group.items.map((item, index) => <li key={index}>
      <p>{item.description || 'В сохранённом отчёте нет пояснения. Откройте задачу для разбора.'}</p>
      {item.source && <p>Источник в отчёте: {item.source}</p>}
      {item.code && <p>Код причины: {item.code}</p>}
      {typeof item.quote === 'string' && item.quote && <><blockquote style={{whiteSpace:'pre-wrap', overflowWrap:'anywhere'}}>{item.quote}</blockquote>
        <p>{item.quote_state === 'exact_unique' ? 'Полная цитата найдена в сохранённой версии текста один раз.' : 'Точное совпадение цитаты не подтверждено.'}
          {item.quote_truncated && ' Показана только часть цитаты.'}</p></>}
    </li>)}</ul>
  </section>)}</>;
}

export function BookTriage({ projectId, bookId }: { projectId: string; bookId: string }) {
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const heading = useRef<HTMLHeadingElement>(null);
  const cursor = cursors[cursors.length - 1];
  const base = `/projects/${encodeURIComponent(projectId)}`;
  const q = useQuery({
    queryKey: ['book-triage', projectId, bookId, cursor], retry: false,
    queryFn: () => api<unknown>(`${base}/books/${encodeURIComponent(bookId)}/triage?${new URLSearchParams({ limit: '10', ...(cursor ? { after: cursor } : {}) })}`),
  });
  const data = isPage(q.data, projectId, bookId) ? q.data : null;
  const scoped = new URLSearchParams({ project: projectId, book: bookId });
  return <section aria-label="Сохранённые замечания книги">
    <h3 ref={heading} tabIndex={-1}>Сохранённые замечания</h3>
    <p>Это неполный обзор, а не публикационный допуск. Актуальность канона и контекста и качество выводов моделей не проверены.</p>
    {q.isFetching && <p role="status">Загружаем сохранённые отчёты…</p>}
    {q.error ? <div role="alert"><p>Не удалось загрузить сохранённые замечания. Их наличие и актуальность неизвестны.</p>
      <button type="button" className="button" onClick={() => void q.refetch()}>Повторить загрузку замечаний</button></div>
      : q.isFetching ? null
      : !data ? <p role="alert">Получены неполные или неподдерживаемые данные отчёта.</p>
      : <>
        <button type="button" className="button" onClick={() => { heading.current?.focus(); void q.refetch(); }}>Обновить замечания</button>
        {data.limitations.length > 0 && <ul>{data.limitations.map((limit, index) => <li key={index}>{limit}</li>)}</ul>}
        {!data.scenes.length && <p>На этой странице нет сцен. Готовность книги не проверена.</p>}
        {data.scenes.map(scene => <article key={scene.scene_id} className="finding">
          <h4>{scene.title}</h4>
          {scene.report_state === 'scene_changed_during_read' ? <p>Сцена изменилась во время загрузки. Обновите данные перед разбором.</p>
            : scene.report_state !== 'saved_snapshot_consistent' ? <p>Отчёт для сохранённой версии не найден или его связь не подтверждена.</p>
            : <>
              <p>Снимок текста и сохранённый отчёт согласованы. Текущий контекст и канон отдельно не проверены.</p>
              {scene.items.length ? <Findings items={scene.items} /> : <p>В этом отчёте нет показанных замечаний. Это не подтверждает готовность сцены.</p>}
              {scene.items_truncated && <p>Показана только часть замечаний этой сцены; полный отчёт доступен в задаче.</p>}
              {scene.run_id && <Link aria-label={`Открыть задачу с отчётом: ${scene.title}`} to={`/runs?${scoped}&run=${encodeURIComponent(scene.run_id)}#task-details`}>Открыть задачу с отчётом</Link>}
            </>}
          <p><Link aria-label={`Открыть сцену: ${scene.title}`} to={`${base}/scenes/${encodeURIComponent(scene.scene_id)}`}>Открыть сцену</Link></p>
        </article>)}
      </>}
    <div className="board-card-actions">
      {cursors.length > 1 && <button type="button" className="button" onClick={() => { heading.current?.focus(); setCursors(old => old.slice(0, -1)); }}>Предыдущая страница замечаний</button>}
      {!q.error && !q.isFetching && data && typeof data.next_after === 'string' && data.next_after && data.next_after !== cursor && <button type="button" className="button" onClick={() => { heading.current?.focus(); setCursors(old => [...old, data.next_after]); }}>Следующая страница замечаний</button>}
    </div>
  </section>;
}
