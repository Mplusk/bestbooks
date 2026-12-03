import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api, json } from './api';
type Plan = {
  snapshot: string;
  run: string;
  title: string;
  branch: string;
  current: boolean;
  reasons: string[];
  checks: string[];
  expected: Record<string, string>;
  rounds: {
    revision: string;
    targets: string[];
    edits: { original: string; replacement: string }[];
  }[];
  decision: null | { action: string; reason: string; at: string };
};
export function RevisionPlans({ path }: { path: string }) {
  const [show, setShow] = useState(false);
  const q = useQuery({
    queryKey: ['revision-plans', path],
    queryFn: () => api<Plan[]>(path),
    enabled: show,
  });
  return (
    <section className="panel">
      <button className="button" aria-expanded={show} onClick={() => setShow(!show)}>
        Планы существенной переработки
      </button>
      {show && (
        <>
          <p>
            Здесь появляются остановленные автоматические правки с превышением лимита. Решение
            касается только показанного плана. Оно не меняет текст, лимиты или допуск и не запускает
            задания.
          </p>
          <button className="button" onClick={() => void q.refetch()}>
            Обновить планы
          </button>
          {q.error ? (
            <p role="alert">Не удалось получить планы.</p>
          ) : q.isFetching ? (
            <p>Загрузка…</p>
          ) : !q.data?.length ? (
            <p>Планов пока нет.</p>
          ) : (
            q.data.map((p) => <Review key={p.snapshot} p={p} path={path} refresh={q.refetch} />)
          )}
        </>
      )}
    </section>
  );
}
function Review({ p, path, refresh }: { p: Plan; path: string; refresh: () => Promise<unknown> }) {
  const [reason, setReason] = useState(''),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  async function decide(action: 'approve_plan' | 'reject_plan') {
    setBusy(true);
    setError('');
    try {
      await api(
        path + '/' + encodeURIComponent(p.run),
        json({ action, snapshot: p.snapshot, reason }),
      );
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось сохранить решение');
    } finally {
      setBusy(false);
    }
  }
  return (
    <article>
      <h3>
        {p.title} · {p.branch}
      </h3>
      {!p.current && (
        <p className="notice">Исторический план. Состав, ветка или версии изменились.</p>
      )}
      {p.reasons.map((r, i) => (
        <p key={i}>{r}</p>
      ))}
      <details>
        <summary>Исходные версии сцен главы</summary>
        {Object.entries(p.expected).map(([id, rev]) => (
          <p key={id}>
            {id} · {rev}
          </p>
        ))}
      </details>
      {p.rounds.map((r, i) => (
        <section key={i}>
          <h4>Шаг {i + 1}</h4>
          <small>Версия {r.revision}</small>
          {r.targets.map((t, j) => (
            <p key={j}>{t}</p>
          ))}
          {r.edits.map((e, j) => (
            <div key={j} style={{ whiteSpace: 'pre-wrap' }}>
              <p>Исходный фрагмент</p>
              <blockquote>{e.original}</blockquote>
              <p>{e.replacement ? 'Предложенный вариант' : 'Предложено удалить фрагмент'}</p>
              {e.replacement && <blockquote>{e.replacement}</blockquote>}
            </div>
          ))}
        </section>
      ))}
      <h4>Порядок ручной работы</h4>
      <ol>
        {p.checks.map((t) => (
          <li key={t}>{t}</li>
        ))}
      </ol>
      {p.decision ? (
        <p>
          {p.decision.action === 'approve_plan'
            ? 'План утверждён для ручной работы'
            : 'План отклонён'}{' '}
          · {new Date(p.decision.at).toLocaleString('ru-RU')} · {p.decision.reason}
        </p>
      ) : (
        p.current && (
          <>
            <label>
              Обоснование решения
              <textarea
                maxLength={2000}
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
            <button
              className="button"
              disabled={busy || !reason.trim()}
              onClick={() => void decide('approve_plan')}
            >
              Утвердить план ручной переработки
            </button>
            <button
              className="button"
              disabled={busy || !reason.trim()}
              onClick={() => void decide('reject_plan')}
            >
              Отклонить план
            </button>
            {error && <p role="alert">{error}</p>}
          </>
        )
      )}
    </article>
  );
}
