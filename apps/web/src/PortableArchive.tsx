import { useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from './api';
type History = { id: string; kind: string; data: unknown; read_only: boolean };
export function ProjectArchive({ projectId }: { projectId: string }) {
  const [include, setInclude] = useState(false),
    [open, setOpen] = useState(false);
  const path = '/projects/' + encodeURIComponent(projectId);
  const history = useQuery({
    queryKey: ['restored-history', projectId],
    queryFn: () => api<History[]>(path + '/history'),
    enabled: open,
  });
  return (
    <section className="transfer-block">
      <h3>Архив проекта</h3>
      <p className="muted">
        Переносимый архив содержит данные проекта. Восстановленный канон требует проверки; это не замена
        резервной копии сервера.
      </p>
      <label className="check-line">
        <input type="checkbox" checked={include} onChange={(e) => setInclude(e.target.checked)} />
        Включить тексты и выбранные результаты старых заданий
      </label>
      <a
        className="plain-link"
        href={'/api/v1' + path + '/archive-export' + (include ? '?include_history_payload=true' : '')}
        download
      >
        Скачать архив проекта ↓
      </a>
      <details onToggle={(e) => setOpen(e.currentTarget.open)}>
        <summary>История из восстановленного архива</summary>
        {history.isLoading ? (
          <p>Загрузка…</p>
        ) : history.error ? (
          <p className="error">Не удалось загрузить историю.</p>
        ) : history.data?.length ? (
          history.data.map((h) => (
            <details key={h.id}>
              <summary>{h.kind} · только чтение</summary>
              <pre className="report-json">{JSON.stringify(h.data, null, 2)}</pre>
            </details>
          ))
        ) : (
          <p className="muted">Импортированной истории нет.</p>
        )}
      </details>
    </section>
  );
}
export function ImportArchive() {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [result, setResult] = useState<{ id: string; title: string; warnings: string[] } | null>(null);
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError('');
    try {
      const data = new FormData(e.currentTarget);
      const r = await api<{ id: string; title: string; warnings: string[] }>('/archives/import', {
        method: 'POST',
        body: data,
      });
      setResult(r);
      await qc.invalidateQueries({ queryKey: ['projects'] });
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось импортировать архив');
    } finally {
      setBusy(false);
    }
  }
  return (
    <details className="transfer-block">
      <summary>Импортировать архив проекта</summary>
      <p className="muted">Создаст отдельный проект; восстановленный канон нужно проверить перед выпуском.</p>
      <form onSubmit={submit}>
        <label>
          Архив BookFactory
          <input required type="file" name="file" accept=".zip,application/zip" />
        </label>
        <button className="button" disabled={busy}>
          Импортировать архив
        </button>
      </form>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {result && (
        <div role="status">
          <p>{result.warnings.join(' ')}</p>
          <Link className="plain-link" to={'/projects/' + encodeURIComponent(result.id)}>
            Открыть «{result.title}» →
          </Link>
        </div>
      )}
    </details>
  );
}
