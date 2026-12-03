import { useQuery } from '@tanstack/react-query';
import { api } from './api';
type Issue = {
  category?: string;
  severity?: string;
  description?: string;
  message?: string;
  quote?: string;
  suggestion?: string;
  evidence_status?: string;
};
type Report = {
  id: string;
  revision_id: string;
  status: string;
  coverage: {
    reason?: string;
    completed?: string[];
    not_run?: string[];
    kind?: string;
    branch_id?: string | null;
  };
  issues: Issue[];
  created_at: string;
};
export function SceneReports({
  projectId,
  sceneId,
  revisionId,
  onAccept,
  disabled,
}: {
  projectId: string;
  sceneId: string;
  revisionId: string;
  onAccept?: (report: Report) => void;
  disabled: boolean;
}) {
  const q = useQuery({
    queryKey: ['reports', projectId, sceneId],
    queryFn: () =>
      api<Report[]>(
        `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/checks`,
      ),
    refetchInterval: 10000,
  });
  return (
    <div className="reports">
      <h3>Отчёты и замечания</h3>
      {q.isLoading ? (
        <p>Загрузка…</p>
      ) : q.error ? (
        <p className="error">Не удалось загрузить отчёты.</p>
      ) : q.data?.length ? (
        q.data.map((r) => (
          <details key={r.id}>
            <summary>
              {r.status} · {r.revision_id === revisionId ? 'Текущая версия' : 'Другая версия'} ·{' '}
              {new Date(r.created_at).toLocaleString('ru-RU')}
            </summary>
            {r.coverage?.reason && <p>{r.coverage.reason}</p>}
            {Boolean(r.coverage?.not_run?.length) && (
              <p>Не выполнены: {(r.coverage?.not_run ?? []).join(', ')}</p>
            )}
            {r.issues?.length ? (
              r.issues.map((f, i) => (
                <div className="finding" key={i}>
                  <strong>
                    {f.severity} · {f.category}
                  </strong>
                  <p>{f.description || f.message}</p>
                  {f.quote && <blockquote>«{f.quote}»</blockquote>}
                  {f.evidence_status && <p>Проверка цитаты: {f.evidence_status}</p>}
                  {f.suggestion && <p>Предложение: {f.suggestion}</p>}
                </div>
              ))
            ) : (
              <p>Замечаний в этом отчёте нет. Это не означает, что выполнены все проверки.</p>
            )}
            {onAccept &&
              r.revision_id === revisionId &&
              r.status === 'PASS' &&
              r.coverage?.kind === 'final_validation' &&
              !r.coverage.branch_id &&
              !r.coverage.not_run?.length && (
                <>
                  <p>Перед принятием сервер сверит версию, канон и контекст проверки.</p>
                  <button className="button" disabled={disabled} onClick={() => onAccept(r)}>
                    Принять сцену по этому отчёту
                  </button>
                </>
              )}
          </details>
        ))
      ) : (
        <p>Пока нет отчётов.</p>
      )}
    </div>
  );
}
