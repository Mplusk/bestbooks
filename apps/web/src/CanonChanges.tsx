import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json, type Fact } from './api';

type Change = {
  id: string;
  status: string;
  base_hash: string;
  new_fact: { subject: string; predicate: string; value: string };
  reason: string;
  impact: { text_matches: { scene_id: string; title: string }[]; revalidate: unknown[] };
};
export function CanonChanges({ projectId }: { projectId: string }) {
  const base = '/projects/' + encodeURIComponent(projectId),
    client = useQueryClient();
  const changes = useQuery({
    queryKey: ['changes', projectId],
    queryFn: () => api<Change[]>(base + '/changes'),
  });
  const facts = useQuery({ queryKey: ['facts', projectId], queryFn: () => api<Fact[]>(base + '/facts') });
  const [picked, setPicked] = useState(''),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false);
  const old = facts.data?.find((f) => f.id === picked);
  async function send(path: string, body: unknown) {
    setBusy(true);
    setError('');
    try {
      await api(base + '/changes' + path, json(body));
      await Promise.all(
        ['changes', 'facts'].map((k) => client.invalidateQueries({ queryKey: [k, projectId] })),
      );
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось сохранить');
      return false;
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="panel">
      <h2>Изменения канона</h2>
      {error && <p role="alert">{error}</p>}
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          const form = e.currentTarget,
            fields = Object.fromEntries(new FormData(form));
          if (
            await send('', {
              ...fields,
              old_id: old?.status === 'accepted' ? old.id : null,
              proposal_id: old?.status === 'proposal' ? old.id : null,
            })
          ) {
            form.reset();
            setPicked('');
          }
        }}
      >
        <label>
          Исходный факт
          <select value={picked} onChange={(e) => setPicked(e.target.value)}>
            <option value="">Новое авторское утверждение</option>
            {facts.data
              ?.filter((f) => ['proposal', 'accepted'].includes(f.status))
              .map((f) => (
                <option key={f.id} value={f.id}>
                  {f.subject} · {f.predicate} · {f.value}
                </option>
              ))}
          </select>
        </label>
        <div key={picked}>
          <label>
            Субъект
            <input name="subject" required defaultValue={old?.subject} />
          </label>
          <label>
            Свойство
            <input name="predicate" required defaultValue={old?.predicate} />
          </label>
          <label>
            Значение
            <input name="value" required defaultValue={old?.value} />
          </label>
        </div>
        <label>
          Источник и причина изменения
          <textarea name="reason" required />
        </label>
        <button className="button" disabled={busy}>
          Проверить влияние
        </button>
      </form>
      {changes.data?.map((c) => (
        <article className="document-row" key={c.id}>
          <strong>
            {c.new_fact.subject} · {c.new_fact.predicate} · {c.new_fact.value}
          </strong>
          <p>{c.reason}</p>
          <small>
            {c.impact.text_matches.length} совпадений в рукописи · {c.impact.revalidate.length} отчётов в
            области проверки
          </small>
          {c.impact.text_matches.length > 0 && (
            <ul>
              {c.impact.text_matches.map((s) => (
                <li key={s.scene_id}>{s.title}</li>
              ))}
            </ul>
          )}
          {c.status === 'proposed' ? (
            <div>
              <button
                className="button primary"
                disabled={busy}
                onClick={() =>
                  void send('/' + c.id + '/decision', { decision: 'approve', base_hash: c.base_hash })
                }
              >
                Принять изменение
              </button>{' '}
              <button
                className="button"
                disabled={busy}
                onClick={() =>
                  void send('/' + c.id + '/decision', { decision: 'reject', base_hash: c.base_hash })
                }
              >
                Отклонить
              </button>
            </div>
          ) : (
            <p>{c.status === 'applied' ? 'Принято' : 'Отклонено'}</p>
          )}
        </article>
      ))}
    </section>
  );
}
