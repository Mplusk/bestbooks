import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';
import { BookQuality } from './BookQuality';
import { Originality } from './Originality';
import { LiteraryHistory } from './LiteraryHistory';
type Audit = { id: string; status: string; error: string | null; created_at: string; report: unknown;
  audit_phase?: string; primary_status?: string | null; verification_status?: string | null; verification_report?: unknown;
  binding?: {provider?:string; model?:string}; verification_binding?: {provider?:string; model?:string} | null };
const auditStatuses: Record<string, string> = {
  queued: 'Ожидает запуска', running: 'Аудит выполняется', waiting_retry: 'Ожидает повторного запроса',
  paused_review: 'Нужна проверка автора', paused_provider: 'Проблема с подключением к модели',
  unknown_remote_outcome: 'Результат запроса неизвестен', failed: 'Аудит завершился с ошибкой',
  PASS: 'Аудит пройден', FAIL: 'Есть существенные замечания', INCONCLUSIVE: 'Аудит не завершён', STALE: 'Результат устарел',
};
const severityLabels: Record<string, string> = { blocker: 'Блокирует выпуск', major: 'Существенное замечание', minor: 'Небольшое замечание', info: 'Информация' };
function auditSummary(value: unknown) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  return value as { summary?: unknown; findings?: unknown; chapter_coverage?: unknown; series_coverage?: unknown; limitations?: unknown; problems?: unknown };
}
function text(value: unknown): string { return typeof value === 'string' ? value : ''; }
type Release = {
  id: string;
  created_at: string;
  manifest_sha256: string;
  manifest: { limitations?: string[] };
  publication?: object | null;
};
export function BookReleases({ projectId, bookId }: { projectId: string; bookId: string }) {
  const base = `/projects/${encodeURIComponent(projectId)}/books/${encodeURIComponent(bookId)}`;
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [message, setMessage] = useState('');
  const audits = useQuery({
    queryKey: ['book-audits', bookId],
    queryFn: () => api<Audit[]>(base + '/audits'),
    refetchInterval: 5000,
  });
  const releases = useQuery({
    queryKey: ['book-releases', bookId],
    queryFn: () => api<Release[]>(base + '/releases'),
  });
  async function post(path: string, body: unknown) {
    setError('');
    setBusy(true);
    try {
      await api(base + path, json(body));
      await Promise.all([
        qc.invalidateQueries({ queryKey: ['book-audits', bookId] }),
        qc.invalidateQueries({ queryKey: ['book-releases', bookId] }),
        qc.invalidateQueries({ queryKey: ['files', projectId] }),
      ]);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Действие не выполнено');
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="transfer-block">
      <BookQuality key={base} base={base} bookId={bookId} />
      <Originality key={'originality'+base} base={base} />
      <LiteraryHistory key={'history'+base} base={base} project={projectId}/>
      <h3>Аудит и выпуск книги</h3>
      <p className="muted">
        Две разные модели проверят снимок книги и контекст. Для длинной книги могут потребоваться несколько платных запросов на каждый проход. Выпуск фиксирует проверенный снимок и не публикуется на внешних площадках.
      </p>
      <button className="button" disabled={busy} onClick={() => void post('/audits', {})}>
        Запустить аудит книги
      </button>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {message && <p role="status">{message}</p>}
      {audits.error && <p className="error">Не удалось загрузить аудиты.</p>}
      {audits.isLoading && <p role="status">Загружаем аудиты…</p>}
      {audits.data?.length === 0 && <p>Аудитов пока нет.</p>}
      {audits.data?.map((a) => {
        const report = auditSummary(a.report);
        const findings = Array.isArray(report?.findings) ? report.findings : [];
        const limitations = Array.isArray(report?.limitations) ? report.limitations.filter((x): x is string => typeof x === 'string') : [];
        const coverage = [ ['Проверка глав', report?.chapter_coverage], ['Проверка серии', report?.series_coverage] ] as const;
        return (
        <div className="document-row" key={a.id}>
          <strong>
            {auditStatuses[a.status] || `Состояние аудита: ${a.status}`} · {new Date(a.created_at).toLocaleString('ru-RU')}
          </strong>
          {a.error && <p>{a.error}</p>}
          {a.status === 'unknown_remote_outcome' && <p>Ответ от провайдера не получен. Неизвестно, завершился ли запрос и был ли он тарифицирован.</p>}
          {a.audit_phase === 'verification' && <p>Повторная независимая проверка ещё не завершена. Первое заключение не подтверждает готовность книги.</p>}
          {a.primary_status && <p>Первая оценка: {auditStatuses[a.primary_status] || a.primary_status}. Повторная оценка: {a.verification_status ? (auditStatuses[a.verification_status] || a.verification_status) : 'ещё нет результата'}.</p>}
          {a.binding?.model && <p className="muted">Первая модель: {a.binding.model} · {a.binding.provider}. Вторая модель: {a.verification_binding?.model || 'не назначена'}{a.verification_binding?.provider ? ` · ${a.verification_binding.provider}` : ''}.</p>}
          {report && <>
            {text(report.summary) && <p>{text(report.summary)}</p>}
            {coverage.map(([label, item]) => {
              if (!item || typeof item !== 'object' || Array.isArray(item)) return null;
              const row = item as { status?: unknown; reason?: unknown };
              return <p key={label}>{label}: {auditStatuses[text(row.status)] || text(row.status) || 'нет результата'}{text(row.reason) && ` · ${text(row.reason)}`}</p>;
            })}
            {!!findings.length && <><p>Замечания аудитора:</p><ul>{findings.map((item, i) => {
              if (!item || typeof item !== 'object' || Array.isArray(item)) return <li key={i}>Некорректное замечание. Подробности в технических данных.</li>;
              const f = item as { severity?: unknown; description?: unknown; message?: unknown; quote?: unknown; suggestion?: unknown };
              return <li key={i}><strong>{severityLabels[text(f.severity)] || text(f.severity) || 'Замечание'}</strong>
                {(text(f.description) || text(f.message)) && <p>{text(f.description) || text(f.message)}</p>}
                {text(f.quote) && <blockquote>«{text(f.quote)}»</blockquote>}
                {text(f.suggestion) && <p>Предложение: {text(f.suggestion)}</p>}</li>;
            })}</ul></>}
            {limitations.map((note, i) => <p key={i}>{note}</p>)}
          </>}
          {a.status === 'FAIL' || a.status === 'INCONCLUSIVE' || a.status === 'paused_review' ?
            <p>Разберите замечания и причины, затем запустите аудит заново для актуального текста.</p> : null}
          {a.report != null && (
            <details>
              <summary>Полные технические данные аудита</summary>
              <pre className="report-json">{JSON.stringify(a.report, null, 2)}</pre>
            </details>
          )}
          {a.verification_report != null && <details>
            <summary>Отчёт второй модели</summary>
            {(() => {
              const verification = auditSummary(a.verification_report);
              const findings = Array.isArray(verification?.findings) ? verification.findings : [];
              return <>{text(verification?.summary) && <p>{text(verification?.summary)}</p>}
                {findings.map((item, i) => {
                  if (!item || typeof item !== 'object' || Array.isArray(item)) return null;
                  const f = item as { description?: unknown; message?: unknown; quote?: unknown };
                  return <div key={i}><p>{text(f.description) || text(f.message)}</p>{text(f.quote) && <blockquote>«{text(f.quote)}»</blockquote>}</div>;
                })}
                <details><summary>Технические данные второй проверки</summary><pre className="report-json">{JSON.stringify(a.verification_report, null, 2)}</pre></details>
              </>;
            })()}
          </details>}
          {a.status === 'PASS' && (
            <button
              className="button"
              disabled={busy}
              onClick={() => void post('/releases', { audit_id: a.id })}
            >
              Зафиксировать архивный выпуск
            </button>
          )}
        </div>
      ); })}
      <h3>Выпуски</h3>
      {releases.error ? (
        <p className="error">Не удалось загрузить выпуски.</p>
      ) : !releases.data?.length ? (
        <p className="muted">Пока нет выпусков.</p>
      ) : (
        releases.data.map((r) => (
          <div key={r.id} className="document-row">
            <strong>{new Date(r.created_at).toLocaleString('ru-RU')}</strong>
            <small>Зафиксированный снимок · {r.manifest_sha256.slice(0, 12)}</small>
            {r.publication ? (
              <details>
                <summary>Выпуск {r.id.slice(0, 8)} прошёл LQE при подготовке к публикации</summary>
                <p>Заключение относится к сохранённому снимку. Для текущего текста обновите сводку.</p>
                <pre className="report-json">{JSON.stringify(r.publication, null, 2)}</pre>
              </details>
            ) : <small>Архивный выпуск без заключения о готовности к публикации</small>}
            {r.manifest.limitations?.map((l) => (
              <p key={l}>{l}</p>
            ))}
            <div className="row-actions">
              {['txt', 'md', 'docx', 'epub', 'pdf'].map((f) => (
                <button
                  className="button"
                  key={f}
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true);
                    setError('');
                    setMessage('');
                    try {
                      await api(
                        `/projects/${encodeURIComponent(projectId)}/files/exports`,
                        json({ book_id: bookId, release_id: r.id, format: f }),
                      );
                      await qc.invalidateQueries({ queryKey: ['files', projectId] });
                      setMessage('Экспорт выпуска сохранён в архиве файлов проекта.');
                    } catch (e) {
                      setError(e instanceof Error ? e.message : 'Ошибка экспорта');
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  Сохранить {f.toUpperCase()}
                </button>
              ))}
            </div>
          </div>
        ))
      )}
    </div>
  );
}
