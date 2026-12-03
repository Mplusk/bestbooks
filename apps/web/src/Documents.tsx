import { SeriesPlanning } from './SeriesPlanning';
import { useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';
import { StyleCards } from './StyleCards';
import { TextSuggestions } from './TextSuggestions';
type Document = {
  id: string;
  kind: 'plan' | 'style' | 'concept' | 'summary';
  title: string;
  content: string;
  approved_at: string | null;
  created_at: string;
  origin?: 'manual' | 'ai' | 'ai_unverified' | 'unknown';
};

function Approval({ project, doc }: { project: string; doc: Document }) {
  const client = useQueryClient();
  const [preview, setPreview] = useState<Document | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const trigger = useRef<HTMLButtonElement>(null);
  const matches = (current?: Document) =>
    !!preview &&
    !!current &&
    !current.approved_at &&
    current.id === preview.id &&
    current.title === preview.title &&
    current.kind === preview.kind &&
    current.origin === preview.origin &&
    current.created_at === preview.created_at &&
    current.content === preview.content;
  const stale = 'Документ изменился. Закройте просмотр и проверьте его заново.';
  async function confirmApproval() {
    if (pending || !preview) return;
    const key = ['documents', project];
    const current = client.getQueryData<Document[]>(key)?.find((row) => row.id === preview.id);
    if (!matches(current)) {
      setError(stale);
      return;
    }
    setPending(true);
    setError('');
    try {
      const approved = await api<Document>(
        `/projects/${encodeURIComponent(project)}/documents/${encodeURIComponent(preview.id)}/approve`,
        json({}),
      );
      if (approved.id !== preview.id || !approved.approved_at)
        throw new Error('Сервер не подтвердил утверждение документа. Обновите страницу.');
      client.setQueryData<Document[]>(key, (rows) =>
        rows?.map((row) => (row.id === approved.id ? approved : row)),
      );
      await Promise.all([
        client.invalidateQueries({ queryKey: key }),
        client.invalidateQueries({ queryKey: ['scene-plans', project] }),
      ]);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Ошибка утверждения');
    } finally {
      setPending(false);
    }
  }
  return (
    <>
      {!preview && (
        <>
          <p>{doc.content}</p>
          {doc.origin === 'ai_unverified' && <p role="status">Документ создан ИИ без подтверждённой независимой проверки. Создайте новое предложение с проверкой.</p>}
          <button
            ref={trigger}
            className="button"
            type="button"
            disabled={doc.origin === 'ai_unverified'}
            onClick={() => {
              setError('');
              setPreview(doc);
            }}
          >
            Утвердить
          </button>
        </>
      )}
      {preview && (
        <section aria-label={`Подтверждение документа «${preview.title}»`} aria-busy={pending}>
          <h3>Утвердить «{preview.title}»?</h3>
          <small>
            Версия от {new Date(preview.created_at).toLocaleString('ru-RU')} · {preview.id}
          </small>
          <p>{preview.content}</p>
          {preview.origin === 'unknown' && <p role="status">Происхождение документа неизвестно, независимая проверка не подтверждена. Внимательно проверьте содержимое перед утверждением.</p>}
          {(!matches(doc) || error) && (
            <p className="error" role="alert">
              {matches(doc) ? error : stale}
            </p>
          )}
          <div className="row-actions">
            <button
              type="button"
              className="button"
              autoFocus
              disabled={pending}
              onClick={() => {
                setPreview(null);
                requestAnimationFrame(() => trigger.current?.focus());
              }}
            >
              Отмена
            </button>
            <button
              type="button"
              className="button primary"
              disabled={pending || !matches(doc)}
              onClick={() => void confirmApproval()}
            >
              {pending ? 'Утверждение…' : 'Утвердить эту версию'}
            </button>
          </div>
        </section>
      )}
    </>
  );
}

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
            <TextSuggestions projectId={id} field="Название документа" value={title} onSelect={setTitle} context={kind === 'plan' ? 'План' : 'Стиль'} maxLength={300} />
            <label>
              Содержание
              <textarea rows={12} required value={content} onChange={(e) => setContent(e.target.value)} />
            </label>
            <TextSuggestions projectId={id} field={kind === 'plan' ? 'План' : 'Описание стиля'} value={content} onSelect={setContent} context={title} />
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
              <article key={id + '/' + d.id} className="document-row">
                <strong>{d.title}</strong>
                <small>
                  {{ plan: 'План', style: 'Стиль', concept: 'Концепция', summary: 'Сводка' }[d.kind]} ·{' '}
                  {d.approved_at ? 'Утверждён' : 'Черновик'}
                </small>
                {d.approved_at ? <p>{d.content}</p> : <Approval project={id} doc={d} />}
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
