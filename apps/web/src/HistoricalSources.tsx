import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';
type Stored = { id: string; name: string; kind: string };
type Source = {
  id: string;
  source_file_id: string;
  status: 'pending' | 'author_recognized_unverified';
  manifest_sha256: string;
  manifest: { title: string; scenes: { scene_id: string; title: string; revision_id: string }[] };
};
export function HistoricalSources({ projectId, bookId }: { projectId: string; bookId: string }) {
  const [file, setFile] = useState(''),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  const qc = useQueryClient();
  const base = `/projects/${encodeURIComponent(projectId)}/books/${encodeURIComponent(bookId)}/historical-sources`;
  const files = useQuery({
    queryKey: ['files', projectId],
    queryFn: () => api<Stored[]>(`/projects/${encodeURIComponent(projectId)}/files`),
  });
  const sources = useQuery({
    queryKey: ['historical-sources', projectId, bookId],
    queryFn: () => api<Source[]>(base),
  });
  async function send(path: string, body: unknown) {
    setBusy(true);
    setError('');
    try {
      await api(base + path, json(body));
      await qc.invalidateQueries({ queryKey: ['historical-sources', projectId, bookId] });
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Действие не выполнено');
      return false;
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="transfer-block">
      <h3>Исторический исходник книги</h3>
      <p className="muted">
        Зафиксируйте ранее написанную книгу вместе с оригиналом и текущими версиями всех её сцен.
        Подтверждение автора не заменяет проверку ИИ и не создаёт выпуск.
      </p>
      <label>
        Оригинал из архива
        <select value={file} onChange={(e) => setFile(e.target.value)}>
          <option value="">Выберите загруженный исходник</option>
          {files.data
            ?.filter((f) => f.kind === 'import_source')
            .map((f) => (
              <option key={f.id} value={f.id}>
                {f.name}
              </option>
            ))}
        </select>
      </label>
      <p className="muted">Все текущие сцены книги должны происходить из выбранного файла.</p>
      <button
        className="button"
        disabled={busy || !file}
        onClick={async () => {
          if (await send('', { source_file_id: file })) setFile('');
        }}
      >
        Зафиксировать исходник
      </button>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {(files.error || sources.error) && <p className="error">Не удалось загрузить исходники.</p>}
      {sources.data?.map((s) => (
        <div className="document-row" key={s.id}>
          <strong>
            {s.status === 'pending' ? 'Ожидает подтверждения' : 'Подтверждён автором · не проверен'}
          </strong>
          <small>
            {files.data?.find((f) => f.id === s.source_file_id)?.name ?? 'Исходный файл'} · сцен:{' '}
            {s.manifest.scenes.length} · снимок {s.manifest_sha256.slice(0, 12)}
          </small>
          {s.status === 'pending' && (
            <button
              className="button"
              disabled={busy}
              onClick={() => {
                if (
                  window.confirm(
                    'Подтвердить этот исторический исходник? Это не означает проверку качества и не создаёт выпуск.',
                  )
                )
                  void send('/' + encodeURIComponent(s.id) + '/recognize', { confirm: true });
              }}
            >
              Подтвердить исходник
            </button>
          )}
        </div>
      ))}
    </section>
  );
}
