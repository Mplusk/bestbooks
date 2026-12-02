import { useState } from 'react';
import { Link } from 'react-router-dom';
import { api, json } from './api';

type Hit = { scene_id: string; revision_id: string; title?: string; text: string; source: string };
export function SourceSearch({ projectId }: { projectId: string }) {
  const base = '/projects/' + encodeURIComponent(projectId) + '/retrieval';
  const [query, setQuery] = useState(''),
    [mode, setMode] = useState('text'),
    [result, setResult] = useState<Hit[] | null>(null);
  const [notice, setNotice] = useState(''),
    [busy, setBusy] = useState(false);
  async function search(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setNotice('');
    try {
      const data = await api<{ items: Hit[]; warning?: string }>(
        base + '?' + new URLSearchParams({ q: query, mode }),
      );
      setResult(data.items);
      setNotice(data.warning ?? '');
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Ошибка поиска');
    } finally {
      setBusy(false);
    }
  }
  async function index() {
    setBusy(true);
    setNotice('');
    try {
      const b = await api<{ status: string }>(base + '/indexes', json({}));
      setNotice('Индекс поставлен в очередь. Состояние: ' + b.status);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Ошибка индексации');
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="panel">
      <h2>Поиск в принятых сценах</h2>
      <form onSubmit={search} className="inline-form">
        <label>
          Фрагмент или вопрос
          <input required maxLength={200} value={query} onChange={(e) => setQuery(e.target.value)} />
        </label>
        <label>
          Способ поиска
          <select value={mode} onChange={(e) => setMode(e.target.value)}>
            <option value="text">По тексту</option>
            <option value="semantic">Текст и смысл</option>
          </select>
        </label>
        <button className="button primary" disabled={busy}>
          Найти
        </button>
      </form>
      {mode === 'semantic' && (
        <button className="button" disabled={busy} onClick={() => void index()}>
          Построить индекс выбранной моделью
        </button>
      )}
      {notice && <p role="status">{notice}</p>}
      {result?.length === 0 && <p>Совпадений в принятых сценах нет.</p>}
      {result?.map((hit, i) => (
        <article className="document-row" key={hit.revision_id + '-' + i}>
          <Link to={'/projects/' + projectId + '/scenes/' + hit.scene_id}>
            {hit.title ?? 'Открыть сцену'}
          </Link>
          <p>{hit.text}</p>
          <small>Ревизия {hit.revision_id.slice(0, 8)}</small>
        </article>
      ))}
    </section>
  );
}
