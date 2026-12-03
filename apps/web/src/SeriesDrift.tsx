import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api, type Book, type Scene } from './api';
import { rhythm } from './ChapterDashboard';

type Volume = Pick<Book, 'id' | 'title' | 'order'>;
type Stats = ReturnType<typeof rhythm>;
const axes = [
  ['mean', 'Слов на фразу'],
  ['speech', 'Реплики, % слов'],
  ['diversity', 'Разные слова, %'],
  ['expressive', 'Групп ! и ? на 100 фраз'],
] as const;
const fmt = (n: number) => n.toLocaleString('ru-RU', { maximumFractionDigits: 1 });

export function movement(values: (number | null)[]) {
  let run = 0;
  return values.map((value, i) => {
    const prev = values[i - 1];
    const step =
      value == null || prev == null ? 0 : Math.sign(Math.round(value * 10) - Math.round(prev * 10));
    run = step && Math.sign(run) === step ? run + step : step;
    return Math.abs(run) >= 2 ? run : 0;
  });
}

function compare(n?: number | null, reference?: number | null) {
  if (n == null) return '—';
  if (reference == null) return fmt(n);
  const diff = Math.round((n - reference) * 10) / 10;
  return fmt(n) + ' (' + (diff > 0 ? '+' : '') + fmt(diff) + ')';
}

async function readVolume(project: string, book: string, signal: AbortSignal) {
  const scenes = await api<Scene[]>(
    '/projects/' + encodeURIComponent(project) + '/books/' + encodeURIComponent(book) + '/scenes',
    { signal },
  );
  if (
    !scenes.length ||
    scenes.some(
      (s) =>
        s.project_id !== project ||
        s.book_id !== book ||
        !s.revision_id ||
        !s.text?.trim() ||
        !/\p{L}/u.test(s.text),
    )
  )
    return null;
  return rhythm(scenes.map((s) => s.text).join('\n'));
}

export function SeriesDrift({ project, books }: { project: string; books: Volume[] }) {
  const [show, setShow] = useState(false);
  const [base, setBase] = useState('');
  const query = useQuery({
    queryKey: ['series-rhythm', project, books.map((b) => b.id)],
    enabled: show && books.length > 1,
    retry: false,
    refetchOnWindowFocus: false,
    gcTime: 0,
    queryFn: async ({ signal }) => {
      const rows: { stats: Stats; error: boolean }[] = [];
      // Keep only aggregates across requests, even for a long series.
      for (const b of books) {
        signal.throwIfAborted();
        try {
          rows.push({ stats: await readVolume(project, b.id, signal), error: false });
        } catch (e) {
          if (signal.aborted) throw e;
          rows.push({ stats: null, error: true });
        }
      }
      return rows;
    },
  });
  if (!books.length) return null;
  const rows = query.data ?? [];
  const index = Math.max(
    0,
    books.findIndex((b) => b.id === base),
  );
  const reference = rows[index]?.stats;
  const trends = axes.flatMap(([key, label]) =>
    movement(rows.map((r) => r.stats?.[key] ?? null)).flatMap((run, i, runs) => {
      if (!run || Math.sign(runs[i + 1]) === Math.sign(run)) return [];
      return [
        label +
          ' · ' +
          (run > 0 ? 'рост' : 'снижение') +
          ' от «' +
          books[i - Math.abs(run)].title +
          '» до «' +
          books[i].title +
          '»',
      ];
    }),
  );
  return (
    <section className="panel">
      <button className="button" aria-expanded={show} onClick={() => setShow(!show)}>
        Изменение стиля между книгами
      </button>
      {show &&
        (books.length < 2 ? (
          <p>Сравнение появится со второй книгой проекта.</p>
        ) : (
          <>
            <p>
              Учитываются все текущие сцены основной ветки, включая черновики, в порядке сцен и книг
              проекта. Расчёт выполняется в браузере. Профиль автора, оценки и текст остаются без
              изменений.
            </p>
            {new Set(books.map((b) => b.order)).size !== books.length && (
              <p className="notice">
                У некоторых книг одинаковый номер. Их порядок в списке может отличаться от
                хронологии серии.
              </p>
            )}
            <button
              className="button"
              disabled={query.isFetching}
              onClick={() => void query.refetch()}
            >
              Обновить сравнение
            </button>
            {query.isFetching ? (
              <p role="status">Считаем показатели книг…</p>
            ) : query.isError ? (
              <p role="alert">Не удалось обновить сравнение.</p>
            ) : (
              <>
                <label>
                  Сравнить с книгой
                  <select value={books[index].id} onChange={(e) => setBase(e.target.value)}>
                    {books.map((b, i) => (
                      <option key={b.id} value={b.id}>
                        {i + 1}. {b.title}
                      </option>
                    ))}
                  </select>
                </label>
                <p>
                  В скобках указана разница с выбранной книгой. Для долей это процентные пункты.
                  Прочерк означает нехватку данных.
                </p>
                {!reference && (
                  <p className="notice">У выбранной книги нет полного текста для сравнения.</p>
                )}
                <div
                  style={{ overflowX: 'auto' }}
                  tabIndex={0}
                  role="region"
                  aria-label="Стиль книг серии"
                >
                  <table>
                    <thead>
                      <tr>
                        <th>Книга</th>
                        <th>Слов</th>
                        {axes.map(([k, label]) => (
                          <th key={k}>{label}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {books.map((b, i) => {
                        const s = rows[i]?.stats;
                        return (
                          <tr key={b.id}>
                            <th scope="row">
                              {i + 1}. {b.title}
                            </th>
                            {s ? (
                              <>
                                <td>{s.length}</td>
                                {axes.map(([k]) => (
                                  <td key={k}>
                                    {compare(s[k], i === index ? null : reference?.[k])}
                                  </td>
                                ))}
                              </>
                            ) : (
                              <td colSpan={5}>
                                {rows[i]?.error ? 'Ошибка загрузки' : 'Нужен текст всех сцен'}
                              </td>
                            )}
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                <h3>Последовательные изменения</h3>
                <p>
                  Отмечаем рост или снижение на протяжении трёх и более соседних книг с точностью до
                  десятых. Пропуски прерывают сравнение.
                </p>
                {trends.length ? (
                  <ul>
                    {trends.map((t, i) => (
                      <li key={i}>{t}</li>
                    ))}
                  </ul>
                ) : (
                  <p>В доступных данных таких изменений пока нет.</p>
                )}
                <small>
                  Фразы разделены конечными знаками и переносами строк. Реплики считаются по строкам
                  с начальным тире или дефисом. Разнообразие слов усредняется по окнам из 50 слов.
                  Ритм и пунктуация помогают выбрать место для перечитывания. Эмоциональность,
                  манеру описания и уместность изменений нужно оценивать по тексту.
                </small>
              </>
            )}
          </>
        ))}
    </section>
  );
}
