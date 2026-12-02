import { useState, type FormEvent } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';

type Preview = {
  filename: string;
  text: string;
  characters: number;
  warnings: string[];
  structure?: {
    headings: { line: number; title: string }[];
    possible_names: string[];
    duplicate_paragraphs: number;
    language_guess: string;
  };
  source_file_id: string;
};
type StoredFile = {
  id: string;
  name: string;
  kind: string;
  quality: string | null;
  size: number;
  created_at: number;
};
const enc = encodeURIComponent;
export function Transfers({ projectId, bookId }: { projectId: string; bookId: string }) {
  const client = useQueryClient();
  const [preview, setPreview] = useState<Preview | null>(null);
  const [title, setTitle] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const files = useQuery({
    queryKey: ['files', projectId],
    queryFn: () => api<StoredFile[]>(`/projects/${enc(projectId)}/files`),
  });
  async function upload(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    setError('');
    setBusy(true);
    try {
      const result = await api<Preview>(`/projects/${enc(projectId)}/files/preview`, {
        method: 'POST',
        body: form,
      });
      setPreview(result);
      setTitle(result.filename.replace(/\.[^.]+$/, ''));
      setMessage('');
      await client.invalidateQueries({ queryKey: ['files', projectId] });
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Ошибка импорта');
    } finally {
      setBusy(false);
    }
  }
  async function commit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!preview) return;
    setError('');
    setBusy(true);
    try {
      await api(
        `/projects/${enc(projectId)}/books/${enc(bookId)}/import`,
        json({ title, text: preview.text, source_file_id: preview.source_file_id }),
      );
      await client.invalidateQueries({ queryKey: ['scenes', projectId, bookId] });
      setPreview(null);
      setMessage('Текст импортирован как черновая сцена.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Ошибка импорта');
    } finally {
      setBusy(false);
    }
  }
  async function exportFile(format: string) {
    setBusy(true);
    setError('');
    try {
      await api(`/projects/${enc(projectId)}/files/exports`, json({ book_id: bookId, format }));
      await client.invalidateQueries({ queryKey: ['files', projectId] });
      setMessage('Черновой экспорт сохранён в архив файлов.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Ошибка экспорта');
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="transfer-block">
      <h3>Импорт и экспорт</h3>
      <p className="muted">Экспорт содержит черновик книги без подтверждения качества.</p>
      <div className="row-actions">
        {['txt', 'md', 'docx', 'epub', 'pdf'].map((f) => (
          <button type="button" className="button" disabled={busy} key={f} onClick={() => void exportFile(f)}>
            Сохранить {f.toUpperCase()}
          </button>
        ))}
      </div>
      <form onSubmit={upload}>
        <label>
          Загрузить текст для предварительного просмотра
          <input type="file" name="file" required accept=".txt,.md,.docx" />
        </label>
        <button className="button" disabled={busy}>
          Предпросмотр
        </button>
      </form>
      {preview && (
        <form onSubmit={commit}>
          <label>
            Название сцены
            <input required value={title} onChange={(e) => setTitle(e.target.value)} />
          </label>
          <p className="muted">
            {preview.warnings.join(' ')} Символов: {preview.characters}. Исходный файл сохраняется в архиве.
          </p>
          {preview.structure && (
            <details>
              <summary>Структура файла</summary>
              <p>
                Язык: {preview.structure.language_guess}. Совпадающие абзацы:{' '}
                {preview.structure.duplicate_paragraphs}.
              </p>
              {preview.structure.headings.map((h) => (
                <p key={h.line}>
                  {h.line} · {h.title}
                </p>
              ))}
              {preview.structure.possible_names.length > 0 && (
                <p>Возможные имена: {preview.structure.possible_names.join(', ')}</p>
              )}
            </details>
          )}
          <label>
            Текст для импорта
            <textarea
              rows={7}
              value={preview.text}
              onChange={(e) => setPreview({ ...preview, text: e.target.value })}
            />
          </label>
          <button className="button" disabled={busy}>
            Создать черновую сцену
          </button>
        </form>
      )}
      {message && <p role="status">{message}</p>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <h3 className="form-title">Архив файлов проекта</h3>
      {files.error ? (
        <p className="error">Не удалось загрузить файлы.</p>
      ) : files.isLoading ? (
        <p>Загрузка…</p>
      ) : files.data?.length ? (
        files.data.map((f) => (
          <div className="document-row" key={f.id}>
            <strong>{f.name}</strong>
            <small>
              {f.kind === 'import_source' ? 'Исходный файл' : 'Экспорт'} · {f.quality || 'источник'} ·{' '}
              {f.size} байт
            </small>
            <a className="plain-link" href={`/api/v1/projects/${enc(projectId)}/files/${enc(f.id)}`} download>
              Скачать {f.name} ↓
            </a>
          </div>
        ))
      ) : (
        <p className="muted">Файлов пока нет.</p>
      )}
    </div>
  );
}
