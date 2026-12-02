import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';

type Branch = {
  id: string;
  title: string;
  is_main: boolean;
  archived: boolean;
  canon_head_id: string | null;
};
type Head = { id: string; title: string; revision_id: string };
type Validation = {
  id: string;
  revision_id: string;
  status: string;
  coverage: { kind?: string; branch_id?: string; not_run?: string[] };
};
type Audit = {
  id: string;
  branch_id: string;
  status: string;
  error: string | null;
  report: { summary?: string; problems?: string[] } | null;
};
const e = encodeURIComponent;
export function BranchChapter({
  projectId,
  chapterId,
  sceneIds,
  branchId,
  onBranch,
}: {
  projectId: string;
  chapterId: string;
  sceneIds: string[];
  branchId: string;
  onBranch: (id: string) => void;
}) {
  const base = `/projects/${e(projectId)}`;
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [message, setMessage] = useState('');
  const branches = useQuery({
    queryKey: ['branches', projectId],
    queryFn: () => api<Branch[]>(base + '/branches'),
  });
  const selected = branches.data?.find((x) => x.id === branchId);
  const heads = useQuery({
    queryKey: ['chapter-heads', projectId, chapterId, branchId, sceneIds.join(',')],
    enabled: !!branchId && !!sceneIds.length,
    queryFn: () =>
      Promise.all(sceneIds.map((id) => api<Head>(`${base}/branches/${e(branchId)}/scenes/${e(id)}`))),
    refetchInterval: 5000,
  });
  const reports = useQuery({
    queryKey: ['chapter-reports', projectId, chapterId, branchId, sceneIds.join(',')],
    enabled: !!branchId && !!sceneIds.length,
    queryFn: () => Promise.all(sceneIds.map((id) => api<Validation[]>(`${base}/scenes/${e(id)}/checks`))),
    refetchInterval: 5000,
  });
  const audits = useQuery({
    queryKey: ['chapter-audits', projectId, chapterId],
    enabled: !!chapterId,
    queryFn: () => api<Audit[]>(`${base}/chapters/${e(chapterId)}/branch-audits`),
    refetchInterval: 5000,
  });
  const validations = Object.fromEntries(
    (heads.data ?? []).flatMap((h, i) => {
      const r = reports.data?.[i]?.find(
        (v) =>
          v.revision_id === h.revision_id &&
          v.status === 'PASS' &&
          v.coverage.kind === 'final_validation' &&
          v.coverage.branch_id === branchId &&
          !v.coverage.not_run?.length,
      );
      return r ? [[h.id, r.id]] : [];
    }),
  );
  const latest = audits.data?.find((a) => a.branch_id === branchId && a.status === 'PASS');
  async function post(path: string, body: unknown, header?: HeadersInit) {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      await api(path, { ...json(body), headers: header });
      await Promise.all([
        qc.invalidateQueries({ queryKey: ['chapter-audits', projectId, chapterId] }),
        qc.invalidateQueries({ queryKey: ['chapter-reports', projectId, chapterId] }),
        qc.invalidateQueries({ queryKey: ['chapter-heads', projectId, chapterId] }),
      ]);
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось выполнить операцию');
      return false;
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="campaign-form">
      <h3>Проверка и принятие варианта</h3>
      <label>
        Рабочая ветка
        <select
          value={branchId}
          onChange={(x) => {
            onBranch(x.target.value);
            setError('');
            setMessage('');
          }}
        >
          <option value="">Без ветки</option>
          {branches.data
            ?.filter((b) => !b.is_main && !b.archived)
            .map((b) => (
              <option key={b.id} value={b.id}>
                {b.title}
              </option>
            ))}
        </select>
      </label>
      {branches.error && <p className="error">Не удалось загрузить ветки.</p>}
      {branchId && (
        <>
          <p className="muted">
            Проверьте каждую текущую сцену, затем запустите аудит главы. Перенос в основную ветку
            подтверждается автором; в режиме автопилота возможен после проверки квалификации профиля и аудита
            главы. Если исходный снимок изменился, потребуется новая ветка.
          </p>
          {heads.error && <p className="error">Сцены не найдены в снимке ветки.</p>}
          {heads.data?.map((h) => (
            <div className="document-row" key={h.id}>
              <strong>{h.title}</strong>
              <small>
                {validations[h.id] ? 'Итоговая проверка пройдена' : 'Требуется итоговая проверка'}
              </small>
              <button
                className="button"
                disabled={busy}
                onClick={async () => {
                  if (
                    await post(
                      '/jobs',
                      { project_id: projectId, scene_id: h.id, branch_id: branchId, kind: 'review' },
                      { 'Idempotency-Key': crypto.randomUUID() },
                    )
                  )
                    setMessage('Проверка сцены запущена. Следите за ней в разделе «Задачи».');
                }}
              >
                Проверить сцену ветки
              </button>
            </div>
          ))}
          <button
            className="button"
            disabled={busy || !heads.data?.length}
            onClick={async () => {
              if (await post(`${base}/chapters/${e(chapterId)}/branch-audits`, { branch_id: branchId }))
                setMessage('Аудит главы поставлен в очередь.');
            }}
          >
            Запустить аудит варианта главы
          </button>
          {audits.error && <p className="error">Не удалось загрузить аудиты главы.</p>}
          {audits.data
            ?.filter((a) => a.branch_id === branchId)
            .slice(0, 5)
            .map((a) => (
              <div className="document-row" key={a.id}>
                <strong>Аудит: {a.status}</strong>
                {a.error && <p>{a.error}</p>}
                {a.report?.summary && <p>{a.report.summary}</p>}
                {Boolean(a.report?.problems?.length) && <p>{a.report?.problems?.join(', ')}</p>}
              </div>
            ))}
          <button
            className="button primary"
            disabled={
              busy ||
              !selected ||
              !latest ||
              Object.keys(validations).length !== sceneIds.length ||
              !sceneIds.length
            }
            onClick={async () => {
              if (
                !selected ||
                !latest ||
                !heads.data ||
                !window.confirm('Принять все проверенные сцены главы в основную ветку?')
              )
                return;
              const expected = Object.fromEntries(heads.data.map((h) => [h.id, h.revision_id]));
              if (
                await post(`${base}/chapters/${e(chapterId)}/accept`, {
                  branch_id: branchId,
                  expected_canon_head_id: selected.canon_head_id,
                  expected_revisions: expected,
                  audit_id: latest.id,
                  validation_ids: validations,
                })
              )
                setMessage(
                  'Глава атомарно принята в основную ветку. Для выпуска повторите итоговую проверку сцен в основном контексте.',
                );
            }}
          >
            Принять главу в основную ветку
          </button>
        </>
      )}
      {message && <p role="status">{message}</p>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
