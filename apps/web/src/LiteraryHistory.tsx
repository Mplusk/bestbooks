import { useState } from 'react';
import { jobStatus } from './jobStatus';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';
import { scoreExplanation } from './scoreExplanation';
type Issue = {
  id: string;
  criterion: string;
  severity: string;
  quote: string;
  explanation: string;
  recommendation: string;
  revision_id: string;
  status: string;
  confidence: number | string | null;
  start: number;
  end: number;
  model: string;
  prompt_hash: string;
};
type Decision = { id: string; target: string; reason: string; action: string; at: string };
type Row = {
  id: string;
  title: string;
  scene_id: string;
  kind: string;
  current: string;
  accepted: string;
  branch: string | null;
  revision_id: string;
  created_at: number;
  status: string;
  changes: {
    before: string;
    after: string | null;
    before_score: { total: number } | null;
    after_score: { total: number } | null;
    fragments: { original: string; replacement: string }[];
    regressions: { status: string; reasons: string[] }[];
  }[];
  comparison?: { original: string; replacement: string; goal: string };
  issues: Issue[];
  decisions: Decision[];
  scores: { revision_id: string; total: number; model: string }[];
};
const labels: Record<string, string> = {
  apply: 'Применить к черновику',
  reject: 'Отклонить',
  false_positive: 'Ложное замечание',
  confirm: 'Подтвердить замечание',
  reopen: 'Вернуть на рассмотрение',
};
Object.assign(labels, {
  dismiss: 'Отклонить замечание',
  accept_as_is: 'Оставить по замыслу автора',
  start_fix: 'Взять в работу',
  fixed: 'Отметить исправленным в текущей версии',
});
const statuses: Record<string, string> = {
  OPEN: 'Открыто',
  CONFIRMED: 'Подтверждено',
  FIX_IN_PROGRESS: 'В работе',
  FIXED: 'Исправлено по отметке автора',
  REJECTED: 'Отклонено',
  FALSE_POSITIVE: 'Ложное замечание',
  ACCEPTED_BY_AUTHOR: 'Оставлено автором',
  REOPENED: 'Открыто повторно',
};
export function LiteraryHistory({ base, project }: { base: string; project: string }) {
  const [open, setOpen] = useState(false),
    [severity, setSeverity] = useState(''),
    [criterion, setCriterion] = useState(''),
    [message, setMessage] = useState(''),
    [busy, setBusy] = useState(false);
  const client = useQueryClient();
  const [status, setStatus] = useState('');
  const data = useQuery({
    queryKey: ['literary-history', base],
    queryFn: () => api<Row[]>(base + '/lqe/history'),
    enabled: open,
  });
  function actions(r: Row, target: string, revision: string) {
    const decisions = r.decisions.filter((d) => d.target === target);
    const choices =
      target === 'comparison'
        ? r.status === 'succeeded'
          ? ['apply', 'reject']
          : ['reject']
        : r.current === revision
          ? ['confirm', 'start_fix', 'dismiss', 'accept_as_is', 'false_positive', 'reopen']
          : ['fixed', 'reopen'];
    return (
      <>
        {decisions.map((d) => (
          <p key={d.id}>
            {new Date(d.at).toLocaleString('ru-RU')} · {labels[d.action]} · {d.reason}
          </p>
        ))}
        {!r.branch && (r.current === revision || target !== 'comparison') && (
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              setBusy(true);
              setMessage('');
              try {
                const result = await api<{ result_id: string | null }>(
                  '/projects/' + project + '/scenes/' + r.scene_id + '/lqe/' + r.id + '/decisions',
                  json({
                    target,
                    revision_id: revision,
                    expected_current_revision: r.current,
                    previous_id: decisions.at(-1)?.id ?? null,
                    action: f.get('action'),
                    reason: f.get('reason'),
                  }),
                );
                setMessage(
                  result.result_id && target === 'comparison'
                    ? 'Создан новый черновик. Повторите проверки сцены.'
                    : 'Решение записано. Результаты проверок сохранены.',
                );
                await client.invalidateQueries();
              } catch (err) {
                setMessage(err instanceof Error ? err.message : 'Не удалось записать решение');
              } finally {
                setBusy(false);
              }
            }}
          >
            <label>
              Решение
              <select required name="action" defaultValue="">
                <option value="">Выберите решение</option>
                {choices.map((k) => (
                  <option key={k} value={k}>
                    {labels[k]}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Обоснование
              <input required name="reason" maxLength={2000} />
            </label>
            <button disabled={busy} className="button">
              Сохранить решение
            </button>
          </form>
        )}
      </>
    );
  }
  const issues = data.data?.flatMap((r) => r.issues) ?? [];
  return (
    <details className="quality-report" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>История оценок и решения автора</summary>
      <p>
        Применение создаёт новый черновик. Для принятия в канон нужны отдельные проверки. Пометка ложного
        замечания сохраняет исходный отчёт.
      </p>
      <button className="button" onClick={() => data.refetch()}>
        Обновить историю
      </button>
      <p>Скачать отчёт по всей книге со всеми решениями и цитатами</p>
      <div className="row-actions">
        {['json', 'md', 'txt', 'docx', 'epub', 'pdf'].map((f) => (
          <a key={f} className="button" href={'/api/v1' + base + '/lqe/report?format=' + f} download>
            {f === 'md' ? 'Markdown' : f.toUpperCase()}
          </a>
        ))}
      </div>
      {data.error && <p role="alert">История недоступна</p>}
      {message && <p role="status">{message}</p>}
      {data.data && (
        <>
          <label>
            Статус замечания
            <select value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">Все</option>
              {Object.entries(statuses).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
          <label>
            Серьёзность
            <select value={severity} onChange={(e) => setSeverity(e.target.value)}>
              <option value="">Все</option>
              {Array.from(new Set(issues.map((i) => i.severity))).map((k) => (
                <option key={k}>{k}</option>
              ))}
            </select>
          </label>
          <label>
            Критерий
            <select value={criterion} onChange={(e) => setCriterion(e.target.value)}>
              <option value="">Все</option>
              {Array.from(new Set(issues.map((i) => i.criterion))).map((k) => (
                <option key={k}>{k}</option>
              ))}
            </select>
          </label>
          {data.data.map((r) => {
            const filtered = r.issues.filter(
              (i) =>
                (!status || i.status === status) &&
                (!severity || i.severity === severity) &&
                (!criterion || i.criterion === criterion),
            );
            if ((status || severity || criterion) && !filtered.length) return null;
            return (
              <details key={r.id}>
                <summary>
                  {r.title} · {new Date(r.created_at * 1000).toLocaleString('ru-RU')} ·{' '}
                  {r.comparison ? 'Сравнение' : r.scores.map((s) => s.total).join(' → ') || 'Нет оценки'} ·{' '}
                  {jobStatus(r.status)}
                </summary>
                {(r.scores.length > 0 || r.changes.some(c => c.before_score || c.after_score)) && <p>{scoreExplanation}</p>}
                {r.scores.map((s, i) => (
                  <p key={i}>
                    {s.model} · {s.total} из 100 · {s.revision_id === r.current ? 'текущая' : 'предыдущая'}{' '}
                    версия {s.revision_id} {s.revision_id === r.accepted ? '· принята' : ''}
                  </p>
                ))}
                {r.changes.map((c, index) => (
                  <section key={index}>
                    <h4>Сравнение версий</h4>
                    <p>
                      До · {c.before_score?.total ?? 'нет оценки'} · {c.before}
                    </p>
                    <p>
                      После · {c.after_score?.total ?? 'нет оценки'} · {c.after ?? 'нет сохранённой версии'}
                    </p>
                    {c.fragments.map((f, n) => (
                      <p key={n}>
                        <del>{f.original}</del> → <ins>{f.replacement}</ins>
                      </p>
                    ))}
                    {c.regressions.map((g, n) => (
                      <p key={n}>
                        Проверка регрессии · {g.status} {g.reasons?.join(' ')}
                      </p>
                    ))}
                  </section>
                ))}
                {r.comparison && (
                  <>
                    <p>{r.comparison.goal}</p>
                    {actions(r, 'comparison', r.revision_id)}
                  </>
                )}
                {filtered.map((i) => (
                  <section key={i.id}>
                    <h4>
                      {i.criterion} · {i.severity} · {statuses[i.status]}
                    </h4>
                    <p>
                      {i.model} · позиция [{i.start}, {i.end}) · уверенность {i.confidence ?? 'не указана'}
                    </p>
                    <blockquote>
                      <mark>{i.quote}</mark>
                    </blockquote>
                    <p>{i.explanation}</p>
                    <p>{i.recommendation}</p>
                    {actions(r, i.id, i.revision_id)}
                    {!r.branch && r.current === i.revision_id && (
                      <details>
                        <summary>Проверить точечную замену</summary>
                        <form
                          onSubmit={async (e) => {
                            e.preventDefault();
                            const f = new FormData(e.currentTarget);
                            setBusy(true);
                            setMessage('');
                            try {
                              await api(
                                '/jobs',
                                json({
                                  project_id: project,
                                  scene_id: r.scene_id,
                                  kind: 'compare',
                                  comparison: {
                                    expected_revision_id: i.revision_id,
                                    original: i.quote,
                                    replacement: f.get('replacement'),
                                    goal: f.get('goal'),
                                  },
                                }),
                              );
                              setMessage(
                                'Сравнение запущено. Рукопись сохранена без изменений. После проверки обновите историю.',
                              );
                              await data.refetch();
                            } catch (err) {
                              setMessage(
                                err instanceof Error ? err.message : 'Не удалось запустить сравнение',
                              );
                            } finally {
                              setBusy(false);
                            }
                          }}
                        >
                          <label>
                            Новый фрагмент
                            <textarea required name="replacement" />
                          </label>
                          <label>
                            Цель сравнения
                            <input
                              required
                              minLength={3}
                              maxLength={1500}
                              name="goal"
                              defaultValue={i.recommendation.slice(0, 1500)}
                            />
                          </label>
                          <button disabled={busy} className="button">
                            Сравнить без изменения текста
                          </button>
                        </form>
                      </details>
                    )}
                  </section>
                ))}
              </details>
            );
          })}
        </>
      )}
    </details>
  );
}
