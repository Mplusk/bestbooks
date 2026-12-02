import { SeriesPlanning } from './SeriesPlanning';
import { useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';
import { StyleCards } from './StyleCards';
type Document = {
  id: string;
  kind: 'plan' | 'style' | 'concept' | 'summary';
  title: string;
  content: string;
  approved_at: string | null;
  created_at: string;
};
export function Documents() {
  const { id = '' } = useParams();
  const client = useQueryClient();
  const [kind, setKind] = useState<'plan' | 'style'>('plan');
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const path = `/projects/${encodeURIComponent(id)}/documents`;
  const q = useQuery({
    queryKey: ['documents', id],
    queryFn: () => api<Document[]>(path),
    refetchInterval: 8000,
  });
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError('');
    try {
      await api(path, json({ kind, title, content }));
      setTitle('');
      setContent('');
      await client.invalidateQueries({ queryKey: ['documents', id] });
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Ошибка сохранения');
    } finally {
      setBusy(false);
    }
  }
  async function approve(doc: Document) {
    if (!window.confirm(`Утвердить «${doc.title}»?`)) return;
    setError('');
    try {
      await api(`${path}/${encodeURIComponent(doc.id)}/approve`, json({}));
      await client.invalidateQueries({ queryKey: ['documents', id] });
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Ошибка утверждения');
    }
  }
  return (
    <div className="page">
      <Link className="back" to={'/projects/' + encodeURIComponent(id)}>
        ‹ К проекту
      </Link>
      <div className="page-heading">
        <div>
          <div className="crumb">Проект / Документы</div>
          <h1>План и стиль</h1>
          <p>Черновые документы и их утверждение.</p>
        </div>
      </div>
      <SeriesPlanning projectId={id} />
      <div className="project-layout">
        <section className="panel">
          <h2>Новый документ</h2>
          <form onSubmit={submit}>
            <label>
              Тип
              <select value={kind} onChange={(e) => setKind(e.target.value as 'plan' | 'style')}>
                <option value="plan">План</option>
                <option value="style">Стиль</option>
              </select>
            </label>
            <label>
              Название
              <input required value={title} onChange={(e) => setTitle(e.target.value)} />
            </label>
            <label>
              Содержание
              <textarea rows={12} required value={content} onChange={(e) => setContent(e.target.value)} />
            </label>
            <button className="button primary" disabled={busy}>
              Сохранить черновик
            </button>
          </form>
        </section>
        <section className="panel">
          <h2>Документы проекта</h2>
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          {q.isLoading ? (
            <p>Загрузка…</p>
          ) : q.error ? (
            <p className="error">Не удалось загрузить документы.</p>
          ) : q.data?.length ? (
            q.data.map((d) => (
              <article key={d.id} className="document-row">
                <strong>{d.title}</strong>
                <small>
                  {{ plan: 'План', style: 'Стиль', concept: 'Концепция', summary: 'Сводка' }[d.kind]} ·{' '}
                  {d.approved_at ? 'Утверждён' : 'Черновик'}
                </small>
                <p>{d.content}</p>
                {!d.approved_at && (
                  <button className="button" onClick={() => void approve(d)}>
                    Утвердить
                  </button>
                )}
              </article>
            ))
          ) : (
            <p className="muted">Документов пока нет.</p>
          )}
        </section>
      </div>
      <div className="search-panel">
        <StyleCards projectId={id} />
      </div>
    </div>
  );
}
