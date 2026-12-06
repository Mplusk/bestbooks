import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from './api';

const labels = {
  subject: 'Уточнить сущность',
  holder: 'Уточнить носителя знания',
  reject_inaccurate: 'Отклонить неточное извлечение',
  correct_assertion: 'Исправить утверждение',
  classify_event: 'Разобрать действие',
};
type Mode = keyof typeof labels;
type Entity = { id: string; name: string; kind: string };
type Fact = { subject: string; predicate: string; value: string; quote: string; holder?: string };
type Decision = {
  kind: string;
  slot: string;
  version: number;
  active: boolean;
  reason: string;
  payload: object;
};
type Source = {
  fact: Fact & { id: string; start_offset: number; end_offset: number; quote_sha256: string };
  accepted: boolean;
  can_set_anchor: boolean;
  anchor: null | { at: string; calendar_id: string; layer: string; justification: string; version: number };
  history: Decision[];
  predicates: string[];
  revision_id: string;
  original_manifest_hash: string;
  original_output_hash: string;
  evidence_fingerprint: string;
  context_hash: string;
};

export function ExtractionDecisions({
  project,
  scene,
  run,
  ids,
  output,
  initialFactId,
  initialMode,
}: {
  project: string;
  scene: string;
  run: string;
  ids: string[];
  output: unknown;
  initialFactId?: string;
  initialMode?: 'correct_assertion' | 'reject_inaccurate';
}) {
  const [id, setId] = useState(() => initialFactId && ids.includes(initialFactId) ? initialFactId : '');
  const facts = (output as { facts?: Fact[] })?.facts;
  const base = '/projects/' + encodeURIComponent(project);
  const path =
    base +
    '/scenes/' +
    encodeURIComponent(scene) +
    '/extractions/' +
    encodeURIComponent(run) +
    '/' +
    encodeURIComponent(id) +
    '/decisions';
  return (
    <section>
      <h4>Авторский разбор извлечения</h4>
      <label>
        Выберите утверждение
        <select value={id} onChange={(e) => setId(e.target.value)}>
          <option value="">Без решения</option>
          {ids.map((x, i) => (
            <option key={x} value={x}>
              {i + 1}. {facts?.[i]?.subject} · {facts?.[i]?.predicate} · {facts?.[i]?.value?.slice(0, 80)}
            </option>
          ))}
        </select>
      </label>
      {id && <Editor key={path} base={base} path={path} scene={scene} initialMode={id === initialFactId ? initialMode : undefined} />}
    </section>
  );
}

function Editor({ base, path, scene, initialMode }: { base: string; path: string; scene: string; initialMode?: 'correct_assertion' | 'reject_inaccurate' }) {
  const qc = useQueryClient();
  const source = useQuery({
    queryKey: ['extraction-decision', path],
    queryFn: () => api<Source>(path),
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    staleTime: 0,
  });
  const entities = useQuery({
    queryKey: ['decision-entities', base],
    queryFn: () => api<Entity[]>(base + '/entities'),
  });
  const events = useQuery({
    queryKey: ['decision-events', base],
    queryFn: () =>
      api<{ id: string; predicate: string; value: string; at: string | null; entity_id: string }[]>(
        base + '/timeline',
      ),
  });
  const [mode, setMode] = useState<Mode>(initialMode || 'subject');
  const [count, setCount] = useState(1);
  const [anchorMessage, setAnchorMessage] = useState('');
  const [busy, setBusy] = useState(false),
    [message, setMessage] = useState('');
  const src = source.data;
  if (source.error) return <p role="alert">{source.error.message}</p>;
  if (!src || source.isFetching) return <p>Загрузка доказательства…</p>;
  const { fact, history } = src;
  const slot = mode === 'subject' || mode === 'holder' ? mode : '';
  const kind = slot ? 'resolve_entity' : mode;
  const previous = history.find((d) => d.kind === kind && d.slot === slot);
  const entity = (name: string, title: string, optional = false, characters = false) => (
    <label>
      {title}
      <select name={name} required={!optional} defaultValue="">
        <option value="">Выберите карточку</option>
        {entities.data
          ?.filter((e) => !characters || e.kind === 'character')
          .map((e) => (
            <option key={e.id} value={e.id}>
              {e.name} · {e.kind} · {e.id.slice(0, 6)}
            </option>
          ))}
      </select>
    </label>
  );
  const event = mode === 'classify_event';
  async function save(f: FormData, active: boolean, s: Source) {
    if (busy) return;
    const get = (k: string) => String(f.get(k) ?? '');
    const rows = Array.from(
      { length: active && (event || mode === 'correct_assertion') ? count : 0 },
      (_, i) => {
        const g = (k: string) => get(i + '-' + k);
        const timing = g('at')
          ? {
              at: g('at'),
              calendar_id: g('calendar'),
              layer: g('layer'),
              quote: g('timeQuote'),
              justification: g('why'),
            }
          : null;
        if (!timing && (g('timeQuote') || g('why') || g('contract')))
          throw new Error('Укажите момент действия или уберите сведения о времени и переходе.');
        const item = { quote: g('quote'), timing };
        return event
          ? {
              ...item,
              actor_entity_id: g('actor'),
              action: g('action'),
              consequences: g('effects'),
              consequences_reason: g('explain'),
              contract: g('contract')
                ? {
                    kind: g('contract'),
                    target_entity_id: g('object'),
                    target_quote: g('objectQuote'),
                    before: g('before'),
                    after: g('after'),
                    before_tick: g('first'),
                    after_tick: g('last'),
                    effects_complete: g('complete') === 'on',
                  }
                : null,
            }
          : {
              ...item,
              subject_entity_id: g('actor'),
              predicate: g('predicate'),
              value: g('value'),
              holder_entity_id: g('holder') || null,
              basis_event_id: g('basis') || null,
            };
      },
    );
    setBusy(true);
    setMessage('');
    try {
      await api(path, {
        method: 'POST',
        body: JSON.stringify({
          kind,
          active,
          target: slot || null,
          reason: get('reason'),
          expected_version: previous?.version ?? 0,
          expected_revision_id: s.revision_id,
          expected_manifest_hash: s.original_manifest_hash,
          expected_output_hash: s.original_output_hash,
          expected_evidence_fingerprint: s.evidence_fingerprint,
          expected_context_hash: s.context_hash,
          ...(active
            ? slot
              ? { entity_id: get('entity') }
              : event
                ? { atoms: rows }
                : mode === 'correct_assertion'
                  ? { corrections: rows }
                  : {}
            : {}),
        }),
      });
      await qc.invalidateQueries({ queryKey: ['extraction-decision'] });
      setCount(1);
      setMessage('Решение записано. Запустите новую проверку канона и стиля для этой сцены.');
    } finally {
      setBusy(false);
    }
  }
  return (
    <div>
      <p>
        {fact.subject} · {fact.predicate} · {fact.value} {fact.holder && ' · ' + fact.holder}
      </p>
      <blockquote>{fact.quote}</blockquote>
      <details>
        <summary>
          Время утверждения ·{' '}
          {src.anchor
            ? src.anchor.calendar_id + ' · ' + src.anchor.at + ' · ' + src.anchor.layer
            : 'не задано'}
        </summary>
        <p>
          Проверенная цитата · версия {src.revision_id} · символы [{fact.start_offset}, {fact.end_offset})
        </p>
        <details>
          <summary>Контрольная сумма цитаты</summary>
          <code>{fact.quote_sha256}</code>
        </details>
        {src.anchor && (
          <p>
            Версия привязки {src.anchor.version} · {src.anchor.justification}
          </p>
        )}
        {!src.can_set_anchor ? (
          <p>Эта версия уже принята. Для изменения времени нужна новая версия сцены.</p>
        ) : (
          <form
            key={src.anchor?.version ?? 0}
            onSubmit={async (e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              if (!f.has('verified') || busy) return;
              setBusy(true);
              setAnchorMessage('');
              try {
                const result = await api<{ at: string; version: number }>(
                  base + '/scenes/' + encodeURIComponent(scene) + '/assertion-time-anchor',
                  {
                    method: 'PUT',
                    body: JSON.stringify({
                      expected_revision_id: src.revision_id,
                      fact_id: fact.id,
                      expected_evidence_fingerprint: src.evidence_fingerprint,
                      expected_version: src.anchor?.version ?? null,
                      at: f.get('at'),
                      calendar_id: f.get('calendar'),
                      layer: f.get('layer'),
                      justification: f.get('reason'),
                    }),
                  },
                );
                setAnchorMessage(
                  'Записан момент ' +
                    result.at +
                    ' (версия привязки ' +
                    result.version +
                    '). Повторите проверку канона и стиля. События мира и принятый канон не изменены.',
                );
                await qc.invalidateQueries({ queryKey: ['extraction-decision'] });
              } catch (err) {
                setAnchorMessage(
                  (err instanceof Error ? err.message : 'Не удалось сохранить время') +
                    ' Сверьте данные и при конфликте загрузите их заново.',
                );
              } finally {
                setBusy(false);
              }
            }}
          >
            <p>
              Укажите время по хронологии книги. При нехватке оснований оставьте привязку незаданной.
              Сохранение обновит форму разбора и сбросит незаписанные поля.
            </p>
            <fieldset disabled={busy}>
              <label>
                Момент утверждения (целое число)
                <input required name="at" pattern="-?[0-9]+" defaultValue={src.anchor?.at ?? ''} />
              </label>
              <label>
                Календарь утверждения
                <input
                  required
                  maxLength={80}
                  name="calendar"
                  defaultValue={src.anchor?.calendar_id ?? ''}
                  placeholder="Например, story"
                />
              </label>
              <label>
                Слой утверждения
                <select required name="layer" defaultValue={src.anchor?.layer ?? ''}>
                  <option value="">Выберите слой</option>
                  <option value="reality">Действительность</option>
                  <option value="dream">Сон</option>
                  <option value="memory">Воспоминание</option>
                  <option value="plan">План</option>
                </select>
              </label>
              <label>
                Основание привязки
                <textarea
                  required
                  maxLength={8000}
                  name="reason"
                  defaultValue={src.anchor?.justification ?? ''}
                />
              </label>
              <label>
                <input required name="verified" type="checkbox" />
                Цитата, версия и время сверены
              </label>
              <button type="submit">
                {src.anchor ? 'Обновить время утверждения' : 'Записать время утверждения'}
              </button>
            </fieldset>
          </form>
        )}
      </details>
      {anchorMessage && <p role="status">{anchorMessage}</p>}
      <p>
        Решение относится только к этой цитате и версии сцены. Для принятия нужны независимая проверка и
        подтверждение событий мира.
      </p>
      {history.map((d) => (
        <details key={d.kind + d.slot + d.version}>
          <summary>
            {labels[(d.slot || d.kind) as Mode]} · версия {d.version} · {d.active ? 'запись' : 'отзыв'}
          </summary>
          <p>{d.reason}</p>
          <pre>{JSON.stringify(d.payload, null, 2)}</pre>
        </details>
      ))}
      {(entities.error || events.error) && (
        <p role="alert">Не удалось загрузить все карточки или события мира.</p>
      )}
      <label>
        Тип решения
        <select
          value={mode}
          disabled={busy}
          onChange={(e) => {
            setMode(e.target.value as Mode);
            setCount(1);
            setMessage('');
          }}
        >
          {(Object.keys(labels) as Mode[])
            .filter(
              (m) =>
                (m !== 'holder' || fact.holder) &&
                (m !== 'classify_event' || fact.predicate.trim().toLowerCase() === 'unclassified'),
            )
            .map((m) => (
              <option key={m} value={m}>
                {labels[m]}
              </option>
            ))}
        </select>
      </label>
      <form
        key={mode + history.length}
        onSubmit={(e) => {
          e.preventDefault();
          const active = (e.nativeEvent as SubmitEvent).submitter?.getAttribute('value') !== 'revoke';
          void save(new FormData(e.currentTarget), active, src).catch((err) => setMessage(String(err)));
        }}
      >
        <fieldset disabled={busy}>
          {slot && entity('entity', 'Связать с карточкой', false, slot === 'holder')}
          {(event || mode === 'correct_assertion') && (
            <>
              {Array.from({ length: count }, (_, i) => {
                const n = (k: string) => i + '-' + k;
                return (
                  <fieldset key={i}>
                    <legend>Фрагмент {i + 1}</legend>
                    <label>
                      Уникальная цитата из исходного фрагмента
                      <textarea required name={n('quote')} defaultValue={i === 0 ? fact.quote : ''} />
                    </label>
                    {entity(
                      n('actor'),
                      event ? 'Кто действует' : 'К чему относится утверждение',
                      false,
                      event,
                    )}
                    {event ? (
                      <>
                        <label>
                          Действие
                          <input required name={n('action')} />
                        </label>
                        <label>
                          Последствия
                          <select name={n('effects')}>
                            <option value="unknown">Не установлены</option>
                            <option value="none">Нет</option>
                            <option value="known">Известны</option>
                          </select>
                        </label>
                        <label>
                          Обоснование последствий
                          <textarea required name={n('explain')} />
                        </label>
                        <details>
                          <summary>Изменение состояния объекта</summary>
                          <label>
                            Переход
                            <select name={n('contract')}>
                              <option value="">Не заявлен</option>
                              <option value="holder_transition">Персонаж получает предмет</option>
                              <option value="opened_transition">Меняется состояние открытия</option>
                            </select>
                          </label>
                          {entity(n('object'), 'Объект', true)}
                          <label>
                            Точная цитата об объекте
                            <input name={n('objectQuote')} />
                          </label>
                          <label>
                            До
                            <input name={n('before')} />
                          </label>
                          <label>
                            Момент до
                            <input name={n('first')} />
                          </label>
                          <label>
                            После
                            <input name={n('after')} />
                          </label>
                          <label>
                            Момент после
                            <input name={n('last')} />
                          </label>
                          <label>
                            <input type="checkbox" name={n('complete')} />
                            Все последствия учтены
                          </label>
                        </details>
                      </>
                    ) : (
                      <>
                        <label>
                          Свойство
                          <select required name={n('predicate')}>
                            <option value="">Выберите свойство</option>
                            {src.predicates.map((p) => (
                              <option key={p}>{p}</option>
                            ))}
                          </select>
                        </label>
                        <label>
                          Значение
                          <input required name={n('value')} />
                        </label>
                        {entity(n('holder'), 'Носитель знания (если есть)', true, true)}
                        <label>
                          Событие-основание
                          <select name={n('basis')}>
                            <option value="">Не указано</option>
                            {events.data?.map((e) => (
                              <option key={e.id} value={e.id}>
                                {e.at} · {entities.data?.find((x) => x.id === e.entity_id)?.name} ·{' '}
                                {e.predicate} · {e.value}
                              </option>
                            ))}
                          </select>
                        </label>
                      </>
                    )}
                    <details>
                      <summary>Время в мире книги</summary>
                      <label>
                        Момент (целое число)
                        <input name={n('at')} pattern="-?[0-9]+" />
                      </label>
                      <label>
                        Календарь
                        <input name={n('calendar')} defaultValue="story" />
                      </label>
                      <label>
                        Слой
                        <select name={n('layer')}>
                          <option value="reality">Действительность</option>
                          <option value="dream">Сон</option>
                          <option value="memory">Память</option>
                          <option value="plan">План</option>
                        </select>
                      </label>
                      <label>
                        Цитата для привязки времени
                        <textarea name={n('timeQuote')} />
                      </label>
                      <label>
                        Основание времени
                        <textarea name={n('why')} />
                      </label>
                    </details>
                  </fieldset>
                );
              })}
              <button type="button" disabled={count >= 30} onClick={() => setCount(count + 1)}>
                Добавить фрагмент
              </button>
              {count > 1 && (
                <button type="button" onClick={() => setCount(count - 1)}>
                  Убрать последний фрагмент
                </button>
              )}
            </>
          )}
          <label>
            Основание решения
            <textarea required name="reason" maxLength={8000} />
          </label>
          <button type="submit">{previous?.active ? 'Записать новую версию' : 'Записать решение'}</button>
          {previous?.active && (
            <button type="submit" value="revoke" formNoValidate>
              Отозвать это решение
            </button>
          )}
        </fieldset>
      </form>
      {message && <p role="status">{message}</p>}
      <button type="button" disabled={busy} onClick={() => void source.refetch()}>
        Загрузить актуальные данные заново
      </button>
    </div>
  );
}
