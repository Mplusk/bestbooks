import { useState, type FormEvent } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { api, json, type Book } from './api';
import { TextSuggestions } from './TextSuggestions';
type Entity = { id: string; name: string; kind: string };
type Deadline = { id: string; entity_id: string; due_book_id: string; description: string };
type Check = { status: string; items: { deadline_id: string; status: string; reason: string }[] };
type Review = { id: string; scene_id: string; status: string; reason: string | null; run_id: string | null };
export function ProjectFollowups({ projectId }: { projectId: string }) {
  const base = '/projects/' + encodeURIComponent(projectId),
    qc = useQueryClient();
  const [entity, setEntity] = useState(''),
    [due, setDue] = useState(''),
    [book, setBook] = useState(''),
    [description, setDescription] = useState(''),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  const entities = useQuery({
    queryKey: ['entities', projectId],
    queryFn: () => api<Entity[]>(base + '/entities'),
  });
  const books = useQuery({ queryKey: ['books', projectId], queryFn: () => api<Book[]>(base + '/books') });
  const deadlines = useQuery({
    queryKey: ['deadlines', projectId],
    queryFn: () => api<Deadline[]>(base + '/storyline-deadlines'),
  });
  const checks = useQuery({
    queryKey: ['storyline-check', projectId, book],
    queryFn: () => api<Check>(base + '/books/' + encodeURIComponent(book) + '/storyline-check'),
    enabled: !!book,
    refetchInterval: 10000,
  });
  const reviews = useQuery({
    queryKey: ['revalidations', projectId],
    queryFn: () => api<Review[]>(base + '/revalidations'),
    refetchInterval: 10000,
  });
  async function change(path: string, body: unknown, method = 'POST') {
    setBusy(true);
    setError('');
    try {
      await api(base + path, json(body, method));
      await Promise.all([
        qc.invalidateQueries({ queryKey: ['deadlines', projectId] }),
        qc.invalidateQueries({ queryKey: ['storyline-check', projectId] }),
        qc.invalidateQueries({ queryKey: ['revalidations', projectId] }),
      ]);
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Действие не выполнено');
      return false;
    } finally {
      setBusy(false);
    }
  }
  async function add(e: FormEvent) {
    e.preventDefault();
    if (await change('/storyline-deadlines', { entity_id: entity, due_book_id: due, description })) {
      setDescription('');
      setEntity('');
      setDue('');
    }
  }
  return (
    <section className="panel">
      <h2>Сюжетные линии и повторные проверки</h2>
      <p className="muted">
        Укажите книгу, к концу которой сюжетная линия должна быть закрыта, и проверяйте сроки по записанным
        событиям.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <form onSubmit={add}>
        <label>
          Сюжетная линия
          <select required value={entity} onChange={(e) => setEntity(e.target.value)}>
            <option value="">Выберите линию</option>
            {entities.data
              ?.filter((x) => x.kind === 'thread')
              .map((x) => (
                <option key={x.id} value={x.id}>
                  {x.name}
                </option>
              ))}
          </select>
        </label>
        <label>
          Закрыть к концу книги
          <select required value={due} onChange={(e) => setDue(e.target.value)}>
            <option value="">Выберите книгу</option>
            {books.data?.map((x) => (
              <option key={x.id} value={x.id}>
                {x.title}
              </option>
            ))}
          </select>
        </label>
        <label>
          Описание срока
          <textarea rows={2} value={description} onChange={(e) => setDescription(e.target.value)} />
        </label>
        <TextSuggestions projectId={projectId} bookId={due || undefined} field="Описание сюжетной линии" value={description} onSelect={setDescription} context={entities.data?.find((x) => x.id === entity)?.name || ''} />
        <button className="button" disabled={busy}>
          Добавить срок
        </button>
      </form>
      {(entities.error || books.error || deadlines.error) && (
        <p className="error">Не удалось загрузить данные сроков.</p>
      )}
      {deadlines.data?.map((d) => (
        <div className="document-row" key={d.id}>
          <strong>
            {entities.data?.find((e) => e.id === d.entity_id)?.name ?? 'Линия'} ·{' '}
            {books.data?.find((b) => b.id === d.due_book_id)?.title ?? 'Книга'}
          </strong>
          {d.description && <p>{d.description}</p>}
          <button
            className="button"
            disabled={busy}
            onClick={() => {
              if (window.confirm('Убрать срок сюжетной линии?'))
                void change('/storyline-deadlines/' + encodeURIComponent(d.id), {}, 'DELETE');
            }}
          >
            Убрать срок
          </button>
        </div>
      ))}
      <label>
        Проверить к концу книги
        <select value={book} onChange={(e) => setBook(e.target.value)}>
          <option value="">Выберите книгу</option>
          {books.data?.map((b) => (
            <option key={b.id} value={b.id}>
              {b.title}
            </option>
          ))}
        </select>
      </label>
      {checks.data && (
        <div role="status">
          <strong>Сроки: {checks.data.status}</strong>
          {checks.data.items.map((x) => (
            <p key={x.deadline_id}>
              {x.status}: {x.reason}
            </p>
          ))}
        </div>
      )}
      {checks.error && <p className="error">Не удалось проверить сроки.</p>}
      <h3>Повторные проверки после изменений канона</h3>
      {reviews.error ? (
        <p className="error">Не удалось загрузить очередь проверок.</p>
      ) : reviews.data?.length ? (
        reviews.data.map((r) => (
          <div className="document-row" key={r.id}>
            <strong>{r.status}</strong>
            <Link to={`${base}/scenes/${encodeURIComponent(r.scene_id)}`}>Открыть затронутую сцену</Link>
            {r.reason && <p>{r.reason}</p>}
            {r.run_id && <Link to={'/runs?project=' + encodeURIComponent(projectId)}>Задачи проекта</Link>}
            {!['queued', 'running', 'succeeded', 'superseded'].includes(r.status) && (
              <button
                className="button"
                disabled={busy}
                onClick={() => void change('/revalidations/' + encodeURIComponent(r.id) + '/run', {})}
              >
                Запустить повторную проверку
              </button>
            )}
          </div>
        ))
      ) : (
        <p className="muted">Ожидающих проверок нет.</p>
      )}
    </section>
  );
}
