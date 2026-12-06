import { useState, useMemo } from 'react';
import { useQueries } from '@tanstack/react-query';
import { api, type Scene } from './api';
import { criteria } from './QualityPolicy';
import { BookQuality } from './BookQuality';
import { scoreExplanation } from './scoreExplanation';

type Chapter = { id: string; title: string; scene_ids: string[] };
type Source = Pick<Scene, 'id' | 'revision_id' | 'text'>;
type Pair = { left_revision_id: string; right_revision_id: string; status: string; reason: string };
type Data = {
  scenes: { scene_id: string; revision_id: string }[];
  reports: {
    current: boolean;
    admission_confirmed?: boolean;
    status: string;
    model: string;
    error?: string;
    report?: {
      quality?: {
        scores: Record<string, number | null>;
        total: number;
        blockers: string[];
        evidence: { severity: string }[];
      };
      output?: { transitions?: Pair[]; _actual_model?: string };
    };
  }[];
};
type Props = {
  base: string;
  book: string;
  chapters: Chapter[];
  scenes: Source[];
  refresh: () => Promise<unknown>;
  select: (id: string) => void;
};
const names: Record<string, string> = {
  PASS: 'Пройдена',
  FAIL: 'Есть замечания',
  INCOMPLETE: 'Не завершена',
  INCONCLUSIVE: 'Недостаточно данных',
  queued: 'В очереди',
  running: 'Проверяется',
  paused_provider: 'Модель недоступна',
  paused_stale: 'Версия изменилась',
  unknown_remote_outcome: 'Нет ответа модели',
};
const fmt = (n: number) => n.toLocaleString('ru-RU', { maximumFractionDigits: 1 });
const words = (s: string) =>
  s
    .normalize('NFC')
    .toLowerCase()
    .match(/\p{L}+(?:[-’']\p{L}+)*/gu) ?? [];
export function rhythm(text: string) {
  const tokens = words(text);
  if (!tokens.length) return null;
  const sentences = text.split(/[.!?…\n]+/u).filter((s) => words(s).length).length;
  const speech = text
    .split(/\r?\n/)
    .filter((s) => /^\s*[—–-]\s/u.test(s))
    .reduce((n, s) => n + words(s).length, 0);
  const counts = new Map<string, number>();
  let sum = 0;
  for (let i = 0; i < tokens.length; i++) {
    counts.set(tokens[i], (counts.get(tokens[i]) ?? 0) + 1);
    if (i >= 50) {
      const t = tokens[i - 50],
        v = counts.get(t)! - 1;
      if (v) counts.set(t, v);
      else counts.delete(t);
    }
    if (i >= 49) sum += counts.size;
  }
  return {
    length: tokens.length,
    mean: tokens.length / sentences,
    speech: (100 * speech) / tokens.length,
    diversity: tokens.length >= 50 ? (2 * sum) / (tokens.length - 49) : null,
    expressive: (100 * (text.match(/[!?]+/g)?.length ?? 0)) / sentences,
  };
}
function measure(c: Chapter, source: Map<string, Source>) {
  const texts = c.scene_ids.map((id) => source.get(id));
  return texts.every((s) => s?.revision_id && s.text.trim())
    ? rhythm(texts.map((s) => s!.text).join('\n'))
    : null;
}
export function chapterRow(
  c: Chapter,
  source: Map<string, Source>,
  data?: Data,
  error = false,
  stats = measure(c, source),
) {
  const texts = c.scene_ids.map((id) => source.get(id));
  const last = data?.reports[0];
  const same =
    stats &&
    data?.scenes.length === texts.length &&
    texts.every(
      (s, i) => s?.id === data.scenes[i].scene_id && s?.revision_id === data.scenes[i].revision_id,
    );
  const row = !error && same && last?.current ? last : undefined;
  const quality = row?.report?.quality;
  const pairs = row?.report?.output?.transitions ?? [];
  const validPairs =
    pairs.length === texts.length - 1 &&
    pairs.every(
      (t, i) =>
        t.left_revision_id === texts[i]?.revision_id &&
        t.right_revision_id === texts[i + 1]?.revision_id,
    );
  const passed = !!(
    row?.admission_confirmed === true &&
    quality &&
    Number.isFinite(quality.total) &&
    validPairs &&
    pairs.every((t) => t.status === 'PASS')
  );
  const status = error
    ? 'Ошибка загрузки'
    : !stats
      ? 'Нужен текст всех сцен'
      : !data
        ? 'Загрузка…'
        : !same
          ? 'Обновите состав и версии'
          : !last
            ? 'Нет проверки'
            : !row
              ? 'Оценка устарела'
              : passed && row.status === 'FAIL'
                ? 'Подтверждена после разбора замечаний'
              : row.status === 'PASS' && !passed
                ? 'Проверка не подтверждена'
                : (names[row.status] ?? row.status);
  return { c, stats, row, quality, pairs, passed, status, validPairs };
}
function delta(n: number | null, prev?: number | null) {
  if (n == null) return '—';
  const d = prev == null ? 0 : Math.round((n - prev) * 10) / 10;
  return fmt(n) + (d ? ' (' + (d > 0 ? '+' : '') + fmt(d) + ')' : '');
}
export function ChapterDashboard(props: Props) {
  const [show, setShow] = useState(false);
  return (
    <section className="panel">
      <button className="button" aria-expanded={show} onClick={() => setShow(!show)}>
        Качество и изменение стиля по главам
      </button>
      {show && <Overview {...props} />}
    </section>
  );
}
function Overview({ base, book, chapters, scenes, refresh, select }: Props) {
  const queries = useQueries({
    queries: chapters.map((c) => {
      const path = base + '/chapters/' + encodeURIComponent(c.id) + '/quality';
      return {
        queryKey: ['chapter-quality', path, c.scene_ids.join(',')],
        queryFn: () => api<Data>(path),
        retry: false,
        refetchInterval: (q: { state: { data?: Data } }) =>
          ['queued', 'running'].includes(q.state.data?.reports[0]?.status ?? '')
            ? 5000
            : (false as const),
      };
    }),
  });
  const source = useMemo(() => new Map(scenes.map((s) => [s.id, s])), [scenes]);
  const metrics = useMemo(() => chapters.map((c) => measure(c, source)), [chapters, source]);
  const rows = chapters.map((c, i) =>
    chapterRow(c, source, queries[i].data, !!queries[i].error, metrics[i]),
  );
  const assigned = new Set(chapters.flatMap((c) => c.scene_ids));
  const missing = scenes.filter((s) => !assigned.has(s.id)).length;
  const issues = rows.flatMap((r) => r.quality?.evidence ?? []);
  const scored = rows.filter((r) => Number.isFinite(r.quality?.total));
  const avg =
    scored.length === rows.length
      ? fmt(scored.reduce((a, r) => a + r.quality!.total, 0) / rows.length)
      : null;
  return (
    <>
      <h2>Основная ветка</h2>
      <p role="status">
        Прошли проверку {rows.filter((r) => r.passed).length} из {rows.length} глав. Актуальных оценок{' '}
        {scored.length}. В этих оценках замечаний {issues.length}, критических{' '}
        {issues.filter((e) => e.severity === 'CRITICAL').length}.
      </p>
      {missing > 0 && <p className="notice">Сцен вне глав · {missing}. Сводка глав их не охватывает.</p>}
      {avg && (
        <p>Среднее по главам с равным весом · {avg} из 100. Условия выпуска проверяются отдельно.</p>
      )}
      {scored.length > 0 && <p>{scoreExplanation}</p>}
      <button
        className="button"
        onClick={() => {
          void refresh();
          queries.forEach((q) => void q.refetch());
        }}
      >
        Обновить главы и оценки
      </button>
      <div style={{ overflowX: 'auto' }} tabIndex={0} role="region" aria-label="Оценки глав">
        <table>
          <thead>
            <tr>
              <th>Глава</th>
              <th>Проверка</th>
              <th>Баллы</th>
              <th>Переходы без замечаний</th>
              <th>Модель</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(({ c, row, status, quality, pairs, validPairs }) => (
              <tr key={c.id}>
                <th scope="row">
                  <button
                    className="button"
                    onClick={() => {
                      select(c.id);
                      document.querySelector('.project-layout')?.scrollIntoView?.();
                    }}
                  >
                    {c.title}
                  </button>
                </th>
                <td>
                  {status}
                  {row?.error && <p>{row.error}</p>}
                  {quality?.blockers.map((b) => <p key={b}>{b}</p>)}
                  {pairs.map(
                    (t, i) =>
                      t.status !== 'PASS' && (
                        <p key={i}>
                          Переход {i + 1} → {i + 2} · {t.reason}
                        </p>
                      ),
                  )}
                </td>
                <td>{quality?.total ?? '—'}</td>
                <td>
                  {validPairs && pairs.length
                    ? pairs.filter((t) => t.status === 'PASS').length + ' из ' + pairs.length
                    : '—'}
                </td>
                <td>{row?.report?.output?._actual_model || row?.model || '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <details>
        <summary>Десять критериев по главам</summary>
        <div style={{ overflowX: 'auto' }} tabIndex={0} role="region" aria-label="Критерии по главам">
          <table>
            <thead>
              <tr>
                <th>Критерий</th>
                {rows.map((r) => (
                  <th key={r.c.id}>{r.c.title}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {criteria.map(([k, title]) => (
                <tr key={k}>
                  <th scope="row">{title}</th>
                  {rows.map((r) => (
                    <td key={r.c.id}>{r.quality?.scores[k] ?? '—'}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
      <h3>Как меняется звучание</h3>
      <p>
        Скобки показывают изменение относительно предыдущей главы. Смена темпа или голоса может быть
        намеренной. Эти наблюдения не влияют на баллы и не запускают редактуру.
      </p>
      <div style={{ overflowX: 'auto' }} tabIndex={0} role="region" aria-label="Ритм и словарь">
        <table>
          <thead>
            <tr>
              <th>Глава</th>
              <th>Слов</th>
              <th>Слов на фразу</th>
              <th>Реплики, % слов</th>
              <th>Разные слова, %</th>
              <th>Групп ! и ? на 100 фраз</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(({ c, stats: s }, i) => {
              const p = rows[i - 1]?.stats;
              return (
                <tr key={c.id}>
                  <th scope="row">{c.title}</th>
                  {s ? (
                    <>
                      <td>{s.length}</td>
                      <td>{delta(s.mean, p?.mean)}</td>
                      <td>{delta(s.speech, p?.speech)}</td>
                      <td>{delta(s.diversity, p?.diversity)}</td>
                      <td>{delta(s.expressive, p?.expressive)}</td>
                    </>
                  ) : (
                    <td colSpan={5}>Нет полного текста</td>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <small>
        По текущему тексту сцен в порядке главы. Границы фраз приблизительны и учитывают переносы строк.
        Репликой считается строка с начальным тире или дефисом, включая слова рассказчика. Разнообразие
        усредняется по окнам из 50 слов без учёта регистра. Знаки препинания сами по себе не измеряют
        эмоции.
      </small>
      <BookQuality base={base + '/books/' + encodeURIComponent(book)} bookId={book} />
    </>
  );
}
