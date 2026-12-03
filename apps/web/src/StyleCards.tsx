import { useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';

export const labels: Record<string, string> = {
  genre: 'Жанр',
  emotion: 'Эмоциональность',
  humor_kind: 'Характер юмора',
  complexity: 'Сложность предложений',
  syntax: 'Синтаксис',
  dialogue_share: 'Доля реплик',
  detail: 'Подробность описаний',
  phrases: 'Характерные обороты',
  comparisons: 'Сравнения',
  openings: 'Начала глав',
  endings: 'Концовки глав',
  requirements: 'Дополнительные требования',
  address: 'Обращения и речевые привычки',
  voice_changes: 'Как меняется речь героя',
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
export function deriveStyle(text: string) {
  const lines = text.split(/\r?\n/).filter((s) => s.trim());
  const lengths = text
    .split(/[.!?…\n]+/u)
    .map((s) => (s.match(/\p{L}+(?:[-’']\p{L}+)*/gu) ?? []).length)
    .filter(Boolean);
  if (!lengths.length) return {};
  const words = lengths.reduce((a, b) => a + b, 0);
  const dialogue = lines.filter((s) => /^\s*[—–-]\s/u.test(s)).length;
  const short = lengths.filter((n) => n <= 5).length;
  return {
    complexity:
      'В образце в среднем ' +
      (words / lengths.length).toFixed(1) +
      ' слов во фразе. Ориентир приблизительный.',
    rhythm:
      'Фраз до пяти слов включительно ' +
      short +
      ' из ' +
      lengths.length +
      '. Сохранять уместные изменения темпа.',
    dialogue_share:
      'Строк с начальным тире или дефисом ' +
      dialogue +
      ' из ' +
      lines.length +
      '. Доля зависит от сцены.',
  };
}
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
    [book, setBook] = useState(''),
    [parent, setParent] = useState<Card | null>(null),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  const scoped = scope === 'chapter' || scope === 'scene';
  const targetPath =
    base + '/books/' + encodeURIComponent(book) + '/' + (scope === 'chapter' ? 'chapters' : 'scenes');
  const targets = useQuery({
    queryKey: ['style-targets', targetPath],
    queryFn: () => api<{ id: string; title: string }[]>(targetPath),
    enabled: scoped && !!book && !parent,
  });
  async function send(path: string, body: unknown) {
    setBusy(true);
    setError('');
    try {
      await api(base + '/style/cards' + path, json(body));
      await client.invalidateQueries({ queryKey: ['style-cards', projectId] });
      await client.invalidateQueries({ queryKey: ['style-metrics'] });
      await client.invalidateQueries({ queryKey: ['chapter-quality'] });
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
      <p>
        В этом проекте правила наследуются от автора к серии, книге, главе и сцене. Уточнять можно только
        незакреплённые поля. Голос персонажа хранится отдельно. На проверку влияют только утверждённые
        версии.
      </p>
      {error && <p role="alert">{error}</p>}
      <form
        ref={form}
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
          const samples = [
            ...(d.get('sample')
              ? [
                  {
                    purpose: parent?.samples[0]?.purpose ?? 'other',
                    text: d.get('sample'),
                    source: d.get('source'),
                  },
                ]
              : []),
            ...(parent?.samples.slice(1) ?? []),
          ];
          if (
            await send('', {
              scope,
              target_id: parent?.target_id || d.get('target_id') || null,
              parent_id: parent?.id ?? null,
              title: d.get('title'),
              fields,
              locks: d.getAll('locked'),
              samples,
              sample_rights_confirmed: d.has('rights'),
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
            <option value="chapter">Глава</option>
            <option value="scene">Сцена</option>
            <option value="voice">Персонаж</option>
          </select>
        </label>
        {scoped &&
          (parent ? (
            <p>Уточнение действует там же, где исходный паспорт · {parent.target_id}</p>
          ) : (
            <>
              <label>
                Книга
                <select required value={book} onChange={(e) => setBook(e.target.value)}>
                  <option value="">Выберите книгу</option>
                  {books.data?.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.title}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                {scope === 'chapter' ? 'Глава' : 'Сцена'}
                <select required key={targetPath} name="target_id">
                  <option value="">Выберите область действия</option>
                  {targets.data?.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.title}
                    </option>
                  ))}
                </select>
              </label>
              {targets.error && <p role="alert">Не удалось загрузить список.</p>}
            </>
          ))}
        {scope === 'book' && (
          <label>
            Книга
            <select required disabled={!!parent} name="target_id" defaultValue={parent?.target_id}>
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
            <select required disabled={!!parent} name="target_id" defaultValue={parent?.target_id}>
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
        {parent?.samples.slice(1).map((s, i) => (
          <details key={i}>
            <summary>Сохранится дополнительный образец · {s.source}</summary>
            <p>{s.text}</p>
          </details>
        ))}
        <label>
          <input type="checkbox" name="rights" /> Подтверждаю право использовать все указанные образцы,
          включая их передачу выбранным моделям при проверке.
        </label>
        <button
          type="button"
          className="button"
          onClick={() => {
            const f = form.current;
            if (!f) return;
            const d = new FormData(f);
            if (!d.has('rights') || !String(d.get('source') ?? '').trim()) {
              setError('Подтвердите права и укажите источник образца.');
              return;
            }
            const values = deriveStyle(String(d.get('sample') ?? ''));
            if (!Object.keys(values).length) {
              setError('Добавьте текст образца.');
              return;
            }
            setError('');
            for (const [k, v] of Object.entries(values)) {
              const input = f.elements.namedItem(k);
              if (input instanceof HTMLInputElement && !input.value.trim()) input.value = String(v);
            }
          }}
        >
          Заполнить пустые поля по образцу
        </button>
        <p>
          В браузере рассчитываются ритм, сложность и доля реплик. Проверьте эти ориентиры перед
          сохранением. Сокращения и переносы строк могут влиять на результат.
        </p>
        <button className="button" disabled={busy}>
          Сохранить версию
        </button>
      </form>
      {cards.data?.map((c) => (
        <article className="document-row" key={c.id}>
          <strong>{c.title}</strong>
          <small>
            {' '}
            ·{' '}
            {
              (
                {
                  author: 'Автор',
                  series: 'Серия',
                  book: 'Книга',
                  chapter: 'Глава',
                  scene: 'Сцена',
                  voice: 'Персонаж',
                } as Record<string, string>
              )[c.scope]
            }
          </small>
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
