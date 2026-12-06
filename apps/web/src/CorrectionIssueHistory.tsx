import { useQuery } from '@tanstack/react-query';
import { api, ApiError } from './api';
import { jobStatus } from './jobStatus';

type LinkedRun = { id: string; status: string };
type Issue = { id: string; source: { quote: string; revision_id: string }; runs: LinkedRun[] };

function parseIssue(value: unknown): Issue | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const row = value as Record<string, unknown>;
  if (!row.source || typeof row.source !== 'object' || Array.isArray(row.source)) return null;
  const source = row.source as Record<string, unknown>;
  if (typeof row.id !== 'string' || !row.id || typeof source.quote !== 'string' || !source.quote.trim()
    || typeof source.revision_id !== 'string' || !source.revision_id || !Array.isArray(row.runs)) return null;
  if (!row.runs.every((run: unknown) => run && typeof run === 'object' && !Array.isArray(run)
    && typeof (run as Record<string, unknown>).id === 'string' && !!(run as Record<string, unknown>).id
    && typeof (run as Record<string, unknown>).status === 'string' && !!(run as Record<string, unknown>).status)) return null;
  return row as unknown as Issue;
}

/** Provenance only: this endpoint does not authorise a retry or a canon change. */
export function CorrectionIssueHistory({ jobId }: { jobId: string }) {
  const q = useQuery({ queryKey: ['correction-issues', jobId],
    queryFn: () => api<unknown>(`/jobs/${encodeURIComponent(jobId)}/issues`), retry: false });
  let items: Issue[] | null = null;
  let incomplete = false;
  if (q.data && typeof q.data === 'object' && !Array.isArray(q.data)) {
    const data = q.data as Record<string, unknown>;
    if (data.scope === 'exact_omission_source' && Array.isArray(data.items)) {
      const parsed = data.items.map(parseIssue);
      incomplete = parsed.some(item => item === null);
      items = parsed.filter((item): item is Issue => item !== null);
    }
  }
  return <section aria-label="Связанные пропуски" className="quality-report">
    <h2>Связанные пропуски</h2>
    <p>Показаны только сохранённые связи с точной цитатой. Статусы запусков не означают исправление, согласие моделей или изменение канона.</p>
    {q.isLoading && <p role="status">Загружаем связи…</p>}
    {q.error ? <div role="alert">
      <p>{q.error instanceof ApiError && q.error.status === 404
        ? 'Сведения недоступны: задача или адрес для получения связей не найдены.'
        : q.error instanceof ApiError && q.error.status === 409
          ? 'Не удалось подтвердить сохранённые связи. Не используйте их как доказательство.'
          : 'Не удалось загрузить связанные пропуски.'}</p>
      <button type="button" className="button" onClick={() => void q.refetch()}>Повторить загрузку</button>
    </div> : !q.isLoading && items === null ? <p role="alert">Получены неполные или неподдерживаемые данные о связях.</p>
      : items && <>
        {incomplete && <p role="alert">Часть записей о связях неполна и не показана.</p>}
        {!items.length && !incomplete && <p>Сохранённых связей с пропусками нет. Это не означает, что другие пропуски отсутствуют.</p>}
        {!!items.length && <ul>{items.map(issue => <li key={issue.id}>
          <p>Точная цитата из сохранённой версии сцены:</p><blockquote style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{issue.source.quote}</blockquote>
          <p>Версия сцены: {issue.source.revision_id}</p>
          {issue.runs.length ? <><p>Связанные запуски:</p><ul>{issue.runs.map((run, i) => <li key={run.id + ':' + i}>
            {jobStatus(run.status)} · {run.id}
          </li>)}</ul></> : <p>Статусы связанных запусков не сохранены.</p>}
        </li>)}</ul>}
      </>}
  </section>;
}
