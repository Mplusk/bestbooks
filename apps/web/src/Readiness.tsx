import { useState } from 'react';
import { specialistRoles } from './specialistRoles';
import { api } from './api';

type Row = { role: string; ready: boolean; reason?: string; model?: string; family?: string };
export function Readiness({ project, book }: { project: string; book: string }) {
  const [rows, setRows] = useState<Row[]>(),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false);
  async function check() {
    setBusy(true);
    setError('');
    const query = new URLSearchParams();
    if (project) query.set('project_id', project);
    if (book) query.set('book_id', book);
    try {
      setRows((await api<{ roles: Row[] }>('/routing/readiness?' + query)).roles);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось проверить назначения');
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="panel">
      <h2>Готовность назначений</h2>
      <button className="button" disabled={busy} onClick={() => void check()}>
        Проверить назначения
      </button>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {rows && (
        <ul>
          {rows.map((row) => (
            <li key={row.role}>
              <strong>{specialistRoles[row.role] || row.role}</strong> · {row.ready ? row.model + ' · ' + row.family : row.reason}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
