import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';

const labels: Record<string, string> = {
  language: 'Язык',
  spelling: 'Орфография и ё',
  tense: 'Время',
  person: 'Лицо',
  pov: 'Точка зрения',
  distance: 'Дистанция рассказчика',
  tone: 'Атмосфера',
  humor: 'Юмор',
  audience: 'Аудитория',
  rhythm: 'Ритм',
  dialogue: 'Диалоги',
  imagery: 'Образы',
  register: 'Регистр',
  thoughts: 'Внутренняя речь',
  preferred: 'Приёмы',
  avoid: 'Нежелательные обороты',
  metaphors: 'Метафоры',
  vocabulary: 'Лексика',
  speech: 'Голос',
  exceptions: 'Исключения',
};
type Card = {
  id: string;
  title: string;
  fields: Record<string, string>;
  scope: string;
  target_id: string;
  approved_at: number | null;
  locks: string[];
  samples: { text: string; source: string; purpose: string }[];
};
export function StyleCards({ projectId }: { projectId: string }) {
  const base = '/projects/' + encodeURIComponent(projectId),
    client = useQueryClient();
  const cards = useQuery({
    queryKey: ['style-cards', projectId],
    queryFn: () => api<Card[]>(base + '/style/cards'),
  });
  const entities = useQuery({
    queryKey: ['entities', projectId],
    queryFn: () => api<{ id: string; name: string; kind: string }[]>(base + '/entities'),
  });
  const books = useQuery({
    queryKey: ['books', projectId],
    queryFn: () => api<{ id: string; title: string }[]>(base + '/books'),
  });
  const [scope, setScope] = useState('series'),
    [parent, setParent] = useState<Card | null>(null),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false);
  async function send(path: string, body: unknown) {
    setBusy(true);
    setError('');
    try {
      await api(base + '/style/cards' + path, json(body));
      await client.invalidateQueries({ queryKey: ['style-cards', projectId] });
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Ошибка сохранения');
      return false;
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="panel">
      <h2>Паспорта стиля и голоса</h2>
      {error && <p role="alert">{error}</p>}
      <form
        key={parent?.id ?? 'new'}
        onSubmit={async (e) => {
          e.preventDefault();
          const f = e.currentTarget,
            d = new FormData(f);
          const fields = Object.fromEntries(
            Object.keys(labels)
              .filter((k) => String(d.get(k) ?? '').trim())
              .map((k) => [k, d.get(k)]),
          );
          const samples = d.get('sample')
            ? [{ purpose: 'other', text: d.get('sample'), source: d.get('source') }]
            : [];
          if (
            await send('', {
              scope,
              target_id: d.get('target_id') || null,
              parent_id: parent?.id ?? null,
              title: d.get('title'),
              fields,
              locks: d.getAll('locked'),
              samples,
            })
          ) {
            setParent(null);
            f.reset();
          }
        }}
      >
        <label>
          Название
          <input name="title" defaultValue={parent?.title} required />
        </label>
        <label>
          Применение
          <select
            value={scope}
            onChange={(e) => {
              setScope(e.target.value);
              setParent(null);
            }}
          >
            <option value="author">Автор</option>
            <option value="series">Серия</option>
            <option value="book">Книга</option>
            <option value="voice">Персонаж</option>
          </select>
        </label>
        {scope === 'book' && (
          <label>
            Книга
            <select required name="target_id" defaultValue={parent?.target_id}>
              {books.data?.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.title}
                </option>
              ))}
            </select>
          </label>
        )}
        {scope === 'voice' && (
          <label>
            Персонаж
            <select required name="target_id" defaultValue={parent?.target_id}>
              {entities.data
                ?.filter((e) => e.kind === 'character')
                .map((e) => (
                  <option key={e.id} value={e.id}>
                    {e.name}
                  </option>
                ))}
            </select>
          </label>
        )}
        <details open>
          <summary>Параметры паспорта</summary>
          {Object.entries(labels).map(([field, label]) => (
            <div key={field}>
              <label>
                {label}
                <input name={field} defaultValue={parent?.fields[field]} />
              </label>
              <label>
                <input
                  type="checkbox"
                  name="locked"
                  value={field}
                  defaultChecked={parent?.locks.includes(field)}
                />{' '}
                Закрепить правило
              </label>
            </div>
          ))}
        </details>
        <label>
          Авторский образец
          <textarea name="sample" defaultValue={parent?.samples[0]?.text} />
        </label>
        <label>
          Источник образца
          <input name="source" defaultValue={parent?.samples[0]?.source} />
        </label>
        <button className="button" disabled={busy}>
          Сохранить версию
        </button>
      </form>
      {cards.data?.map((c) => (
        <article className="document-row" key={c.id}>
          <strong>{c.title}</strong>
          <p>
            {Object.entries(c.fields)
              .map(([k, v]) => labels[k] + ' — ' + v)
              .join(' · ')}
          </p>
          <small>{c.approved_at ? 'Утверждён' : 'Черновик'}</small>
          <div>
            {!c.approved_at && (
              <button
                className="button"
                disabled={busy}
                onClick={() => void send('/' + c.id + '/approve', {})}
              >
                Утвердить
              </button>
            )}{' '}
            <button
              className="button"
              onClick={() => {
                setScope(c.scope);
                setParent(c);
              }}
            >
              Новая версия
            </button>
          </div>
        </article>
      ))}
    </section>
  );
}
