import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';
import { worldCalendar, worldKind, worldLayer, worldPredicate } from './worldLabels';

type Mode = 'anchor' | 'event' | 'transition';
type Prior = { reference: string; predicate: string; value: string; at: string };
type Entity = { id: string; name: string; kind: string };
type Fact = {
  fact_id: string;
  subject: string;
  predicate: string;
  value: string;
  quote: string;
  mode: Mode | null;
  entities: Entity[];
  blocked: string | null;
  previous?: Prior | null;
  transition_only?: boolean;
};
type Source = {
  revision_id: string;
  snapshot: string;
  at: string | null;
  calendar_id: string;
  layer: string;
  rows: Fact[];
};
type Item = {
  fact_id: string;
  entity_id: string;
  quote: string;
  mode: Mode;
  at: string;
  reason: string;
  expected_prior?: Prior;
  confirm_transition?: true;
};
type Batch = { expected_revision_id: string; snapshot: string; rows: Item[] };
type Result = { registered: number; events: number; anchors: number };
const modes = {
  anchor: 'Только привязка времени',
  event: 'Событие мира и привязка времени',
  transition: 'Подтвердить смену состояния',
};
function eligible(row: Fact) {
  return !row.blocked && !!row.mode && row.entities.length === 1;
}
function record(v: unknown, keys: string[]) {
  if (
    !v ||
    typeof v !== 'object' ||
    Array.isArray(v) ||
    Object.keys(v).some((k) => !keys.includes(k))
  )
    throw new Error('Проверьте поля JSON по шаблону.');
  return v as Record<string, unknown>;
}
export function validateBatch(source: Source, input: unknown): Batch {
  const draft = record(input, ['expected_revision_id', 'snapshot', 'rows']);
  if (draft.expected_revision_id !== source.revision_id || draft.snapshot !== source.snapshot)
    throw new Error('Версия или снимок не совпадают. Обновите сведения.');
  if (!Array.isArray(draft.rows) || !draft.rows.length || draft.rows.length > 100)
    throw new Error('Выберите от одного до ста утверждений.');
  const seen = new Set<string>();
  const rows = draft.rows.map((value, i): Item => {
    const r = record(value, ['fact_id', 'entity_id', 'quote', 'mode', 'at', 'reason']);
    const f = source.rows.find((x) => x.fact_id === r.fact_id);
    const prefix = 'Строка ' + (i + 1) + '. ';
    if (!f || !eligible(f) || seen.has(f.fact_id))
      throw new Error(prefix + 'Утверждение отсутствует, недоступно или повторяется.');
    seen.add(f.fact_id);
    if (r.entity_id !== f.entities[0].id || ('quote' in r && r.quote !== f.quote))
      throw new Error(prefix + 'Не совпадает карточка или точная цитата.');
    if (
      !(r.mode === 'anchor' && !f.transition_only) &&
      !(r.mode === 'event' && f.mode === 'event') &&
      !(r.mode === 'transition' && f.previous)
    )
      throw new Error(prefix + 'Проверьте вид записи.');
    if (
      typeof r.at !== 'string' ||
      !/^-?(0|[1-9]\d{0,18})$/.test(r.at) ||
      BigInt(r.at) < -(2n ** 63n) ||
      BigInt(r.at) > 2n ** 63n - 1n
    )
      throw new Error(prefix + 'Укажите целую отметку времени строкой в диапазоне int64.');
    if (typeof r.reason !== 'string' || !r.reason.trim() || Array.from(r.reason.trim()).length > 1000)
      throw new Error(prefix + 'Объясните выбор времени и записи, до 1000 символов.');
    return {
      fact_id: f.fact_id,
      entity_id: f.entities[0].id,
      quote: f.quote,
      mode: r.mode,
      at: r.at,
      reason: r.reason.trim(),
    };
  });
  const latest = new Map<string, Prior>();
  rows.sort((a, b) => (BigInt(a.at) < BigInt(b.at) ? -1 : BigInt(a.at) > BigInt(b.at) ? 1 : 0));
  for (const r of rows) {
    const f = source.rows.find((x) => x.fact_id === r.fact_id)!;
    const key = JSON.stringify([r.entity_id, f.predicate === 'lost' ? 'holder' : f.predicate]);
    if (r.mode === 'anchor') continue;
    const prior = latest.get(key) ?? f.previous;
    if (prior && BigInt(prior.at) >= BigInt(r.at))
      throw new Error('Каждое новое состояние должно следовать за предыдущим.');
    if (r.mode === 'transition' && prior) r.expected_prior = prior;
    latest.set(key, {
      reference: 'fact:' + r.fact_id,
      predicate: f.predicate,
      value: f.value,
      at: r.at,
    });
  }
  return { expected_revision_id: source.revision_id, snapshot: source.snapshot, rows };
}
function Evidence({ fact: f }: { fact: Fact }) {
  return (
    <>
      <p>
        {f.subject} · {worldPredicate(f.predicate)} · {f.value}
      </p>
      <blockquote style={{ whiteSpace: 'pre-wrap' }}>{f.quote}</blockquote>
      {f.previous && (
        <p>
          Последнее записанное состояние · {f.previous.at} · {worldPredicate(f.previous.predicate)} ·{' '}
          {f.previous.value}
        </p>
      )}
      <p>
        Утверждение · <code>{f.fact_id}</code>
      </p>
      {f.entities.map((e) => (
        <p key={e.id}>
          Карточка · {e.name} · {worldKind(e.kind)} · <code>{e.id}</code>
        </p>
      ))}
    </>
  );
}
export function WorldObservations({
  project,
  scene,
  run,
}: {
  project: string;
  scene: string;
  run: string;
}) {
  const path =
    '/projects/' +
    encodeURIComponent(project) +
    '/scenes/' +
    encodeURIComponent(scene) +
    '/reviews/' +
    encodeURIComponent(run) +
    '/world-observations';
  const [open, setOpen] = useState(false),
    [done, setDone] = useState<Result>();
  const q = useQuery({
    queryKey: ['world-observations', path],
    queryFn: () => api<Source>(path),
    enabled: open && !done,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  return (
    <details
      className="quality-report"
      onToggle={(e) => setOpen(e.currentTarget.open)}
      style={{ overflowWrap: 'anywhere' }}
    >
      <summary>Разобрать события и время по цитатам</summary>
      {done ? (
        <p role="status">
          Зарегистрировано утверждений {done.registered}, событий {done.events}, привязок времени{' '}
          {done.anchors}. Запустите новую проверку сцены. Принятие сцены выполняется отдельно.
        </p>
      ) : (
        <>
          <p>
            Отметьте только подтверждённые наблюдения. Для уже зарегистрированного события выберите
            только время. Неоднозначные имена разберите отдельно в разделе «Авторский разбор
            извлечения». Не назначайте общее имя всей серии ради одной цитаты.
          </p>
          <p>Порядок работы: сверьте цитату с карточкой мира, выберите время и объясните основание. Затем проверьте предпросмотр и подтвердите запись.</p>
          <button
            type="button"
            className="button"
            disabled={q.isFetching}
            onClick={() => q.refetch()}
          >
            Обновить доказательства
          </button>
          {q.isFetching ? (
            <p>Загрузка…</p>
          ) : q.error ? (
            <p role="alert">{q.error.message}</p>
          ) : (
            q.data && <Editor key={q.data.snapshot} source={q.data} path={path} applied={setDone} />
          )}
        </>
      )}
    </details>
  );
}
function Editor({
  source: s,
  path,
  applied,
}: {
  source: Source;
  path: string;
  applied: (r: Result) => void;
}) {
  const qc = useQueryClient();
  const [preview, setPreview] = useState<Batch>(),
    [busy, setBusy] = useState(false),
    [confirmed, setConfirmed] = useState(false),
    [error, setError] = useState(''),
    [importing, setImporting] = useState(false);
  const wrap = (rows: unknown[]) => ({
    expected_revision_id: s.revision_id,
    snapshot: s.snapshot,
    rows,
  });
  const template = wrap(
    s.rows.filter(eligible).map((f) => ({
      fact_id: f.fact_id,
      entity_id: f.entities[0].id,
      mode: f.mode,
      at: '',
      reason: '',
    })),
  );
  function prepare(form: FormData) {
    setConfirmed(false);
    setError('');
    try {
      const draft = importing
        ? JSON.parse(String(form.get('draft')))
        : wrap(
            s.rows
              .filter((f) => form.has('choose-' + f.fact_id))
              .map((f) => ({
                fact_id: f.fact_id,
                entity_id: f.entities[0]?.id,
                mode: form.get('mode-' + f.fact_id),
                at:
                  String(form.get('at-' + f.fact_id) ?? '').trim() ||
                  String(form.get('commonAt') ?? '').trim(),
                reason:
                  String(form.get('reason-' + f.fact_id) ?? '').trim() || form.get('commonReason'),
              })),
          );
      setPreview(validateBatch(s, draft));
    } catch (e) {
      setError(
        e instanceof SyntaxError
          ? 'Не удалось прочитать JSON. Сверьтесь с шаблоном.'
          : e instanceof Error
            ? e.message
            : 'Проверьте выбранные строки.',
      );
    }
  }
  async function submit(batch: Batch) {
    if (busy || (!confirmed && batch.rows.some((r) => r.mode === 'transition'))) return;
    setBusy(true);
    setError('');
    try {
      const result = await api<Result>(
        path,
        json({
          ...batch,
          rows: batch.rows.map((r) =>
            r.mode === 'transition' ? { ...r, confirm_transition: true } : r,
          ),
        }),
      );
      applied(result);
      for (const k of [
        'timeline',
        'world-state',
        'decision-events',
        'extraction-decision',
        'chapter-quality',
        'book-quality',
        'job',
        'jobs',
      ])
        void qc.invalidateQueries({ queryKey: [k] });
    } catch (e) {
      setPreview(undefined);
      setError(
        (e instanceof Error ? e.message : 'Не удалось подтвердить запись.') +
          ' Обновите доказательства перед повтором.',
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <p>
        Ревизия · <code>{s.revision_id}</code>
      </p>
      <p>
        Снимок · <code>{s.snapshot}</code>
      </p>
      <p>
        Календарь · {s.calendar_id ? worldCalendar(s.calendar_id) : 'не задан'} · слой {s.layer ? worldLayer(s.layer) : 'не задан'} · отметка сцены{' '}
        {s.at ?? 'не задана'}
      </p>
      {!s.rows.length && <p>Для этой проверки нет утверждений для разбора. Изучите остальные результаты задачи или запустите новую проверку, если текст изменился.</p>}
      <div hidden={!!preview}>
        <label>
          <input
            type="checkbox"
            checked={importing}
            onChange={(e) => {
              setImporting(e.target.checked);
              setError('');
            }}
          />{' '}
          Вставить редакторский черновик JSON
        </label>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            prepare(new FormData(e.currentTarget));
          }}
        >
          <fieldset hidden={!importing} disabled={!importing}>
            <p>
              Скопируйте шаблон, оставьте только проверенные строки, заполните at строкой и reason
              пояснением. Поле quote необязательно. Точная цитата будет взята из этого снимка и
              показана перед записью. Можно заменить event на anchor для привязки без нового события.
              Для изменения ранее записанного состояния укажите transition. Проверьте переход в
              предпросмотре.
            </p>
            <label>
              Шаблон доступных строк
              <textarea readOnly rows={6} value={JSON.stringify(template, null, 2)} />
            </label>
            <label>
              Черновик решений JSON
              <textarea name="draft" rows={7} required />
            </label>
            {importing && (
              <button className="button" disabled={!template.rows.length}>
                Проверить и показать перед записью
              </button>
            )}
            {importing && error && <p role="alert">{error}</p>}
          </fieldset>
          <fieldset hidden={importing} disabled={importing}>
            <legend>Общие значения для отмеченных строк</legend>
            <p>
              Используйте их, только если время и основание действительно совпадают. Индивидуальные
              значения имеют приоритет.
            </p>
            <label>
              Общая отметка времени
              <input name="commonAt" />
            </label>
            <label>
              Общее основание
              <textarea name="commonReason" maxLength={1000} />
            </label>
          </fieldset>
          {s.rows.map((f, i) => (
            <article key={f.fact_id}>
              <strong>Утверждение {i + 1}</strong>
              <Evidence fact={f} />
              {!eligible(f) ? (
                <p>{f.blocked || 'Нет однозначного соответствия. Нужен отдельный разбор.'}</p>
              ) : (
                <fieldset hidden={importing} disabled={importing}>
                  <label>
                    <input type="checkbox" name={'choose-' + f.fact_id} /> Включить утверждение{' '}
                    {i + 1}
                  </label>
                  <label>
                    Вид записи
                    <select name={'mode-' + f.fact_id} defaultValue={f.mode!}>
                      {f.mode === 'event' && <option value="event">{modes.event}</option>}
                      {f.previous && <option value="transition">{modes.transition}</option>}
                      {!f.transition_only && <option value="anchor">{modes.anchor}</option>}
                    </select>
                  </label>
                  <label>
                    Отметка для утверждения {i + 1}
                    <input name={'at-' + f.fact_id} />
                  </label>
                  <label>
                    Основание для утверждения {i + 1}
                    <textarea name={'reason-' + f.fact_id} maxLength={1000} />
                  </label>
                </fieldset>
              )}
            </article>
          ))}
          {!importing && (
            <button className="button" disabled={!template.rows.length}>
              Проверить и показать перед записью
            </button>
          )}
        </form>
      </div>
      {!importing && error && <p role="alert">{error}</p>}
      {preview && (
        <section>
          <h4>Предпросмотр · утверждений {preview.rows.length}</h4>
          <p>
            Проверьте каждую цитату, карточку, время и основание. Запись изменит данные мира. Текст
            сцены останется прежним.
          </p>
          {preview.rows.map((r) => (
            <article key={r.fact_id}>
              <Evidence fact={s.rows.find((f) => f.fact_id === r.fact_id)!} />
              <strong>
                {modes[r.mode]} · {r.at}
              </strong>
              <p>{r.reason}</p>
              {r.expected_prior && (
                <p>
                  Переход от {worldPredicate(r.expected_prior.predicate)} «{r.expected_prior.value}» в момент{' '}
                  {r.expected_prior.at} ({r.expected_prior.reference}) к «
                  {s.rows.find((f) => f.fact_id === r.fact_id)!.value}» в момент {r.at}. История
                  сохранится.
                </p>
              )}
            </article>
          ))}
          <button
            type="button"
            className="button"
            disabled={busy}
            onClick={() => setPreview(undefined)}
          >
            Вернуться без записи
          </button>
          {preview.rows.some((r) => r.mode === 'transition') && (
            <label>
              <input
                type="checkbox"
                checked={confirmed}
                onChange={(e) => setConfirmed(e.target.checked)}
              />
              Подтверждаю каждый переход по цитате и предыдущему состоянию
            </label>
          )}
          <button
            type="button"
            className="button"
            disabled={busy || (!confirmed && preview.rows.some((r) => r.mode === 'transition'))}
            onClick={() => submit(preview)}
          >
            Зарегистрировать показанные записи
          </button>
        </section>
      )}
    </>
  );
}
