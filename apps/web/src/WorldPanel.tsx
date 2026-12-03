import { StoryTime, timePayload } from './StoryTime';
import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';
import { TextSuggestions } from './TextSuggestions';
import { worldKind, worldPredicate, worldLayer, worldCalendar } from './worldLabels';

type Entity = { id: string; name: string; kind: string; description: string };
type Entry = {
  timing?: { display_label?: string; start_min?: string; start_max?: string; calendar_id: string };
  id: string;
  entity_id: string;
  predicate: string;
  value: string;
  source: string;
  at: string | null;
  holder_id: string | null;
  layer: string;
};
const kinds: Record<string, string> = {
  character: 'Персонаж',
  place: 'Место',
  item: 'Предмет',
  secret: 'Тайна',
  thread: 'Сюжетная линия',
  rule: 'Правило мира',
  organization: 'Организация',
  other: 'Другое',
};
const predicates: Record<string, string> = {
  status: 'Состояние',
  health: 'Здоровье',
  location: 'Местоположение',
  owner: 'Владелец',
  holder: 'У кого находится',
  lost: 'Потеря предмета',
  holds_clue: 'Улика',
  knows: 'Знает',
  inferred: 'Сделал вывод',
  revealed: 'Раскрыто читателю',
  belief: 'Убеждение',
  opened: 'Начало линии',
  resolved: 'Развязка',
  exception: 'Исключение',
  ability: 'Способность',
};
const layers: Record<string, string> = {
  reality: 'Действительность',
  dream: 'Сон',
  memory: 'Воспоминание',
  plan: 'План',
};
const options = (labels: Record<string, string>) =>
  Object.entries(labels).map(([v, l]) => (
    <option key={v} value={v}>
      {l}
    </option>
  ));
const num = (v: FormDataEntryValue | null) => (v === '' || v === null ? null : Number(v));

export function WorldPanel({ projectId }: { projectId: string }) {
  const [entityName, setEntityName] = useState('');
  const [entityDescription, setEntityDescription] = useState('');
  const [entityKind, setEntityKind] = useState('character');
  const base = '/projects/' + encodeURIComponent(projectId);
  const qc = useQueryClient();
  const entities = useQuery({
    queryKey: ['entities', projectId],
    queryFn: () => api<Entity[]>(base + '/entities'),
  });
  const timeline = useQuery({
    queryKey: ['timeline', projectId],
    queryFn: () => api<Entry[]>(base + '/timeline'),
  });
  const [stamp, setStamp] = useState('1'),
    [reader, setReader] = useState('1'),
    [calendar, setCalendar] = useState('story'),
    [layer, setLayer] = useState('reality');
  const [predicate, setPredicate] = useState('status'),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false);
  const state = useQuery({
    queryKey: ['world-state', projectId, stamp, reader, layer, calendar],
    queryFn: () =>
      api<{ items: Entry[]; uncertain: Entry[] }>(
        base +
          '/world-state?' +
          new URLSearchParams({
            ...(stamp ? { at: stamp } : {}),
            ...(reader ? { reading_order: reader } : {}),
            layer,
            calendar_id: calendar,
          }),
      ),
  });
  const list = entities.data ?? [];
  const name = (id: string) => list.find((e) => e.id === id)?.name ?? '…';
  async function submit(event: React.FormEvent<HTMLFormElement>, path: string) {
    event.preventDefault();
    const form = event.currentTarget,
      data = new FormData(form);
    const body =
      path === '/entities'
        ? Object.fromEntries(data)
        : {
            ...Object.fromEntries(data),
            at: data.get('at') || null,
            reading_order: num(data.get('reading_order')),
            holder_id: data.get('holder_id') || null,
            basis_id: data.get('basis_id') || null,
            ...timePayload(data),
          };
    setError('');
    setBusy(true);
    try {
      await api(base + path, json(body));
      form.reset();
      if (path === '/entities') {
        setEntityName('');
        setEntityDescription('');
        setEntityKind('character');
      }
      setPredicate('status');
      await Promise.all(
        ['entities', 'timeline', 'world-state'].map((k) =>
          qc.invalidateQueries({ queryKey: [k, projectId] }),
        ),
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось сохранить');
    } finally {
      setBusy(false);
    }
  }
  function entry(row: Entry) {
    return (
      <article className="document-row" key={row.id}>
        <strong>
          {name(row.entity_id)} · {worldPredicate(row.predicate)}
        </strong>
        <p>
          {row.value}
          {row.holder_id ? ' · ' + name(row.holder_id) : ''}
        </p>
        <small>
          {worldLayer(row.layer)} ·{' '}
          {row.timing?.display_label ||
            (row.timing?.start_min
              ? worldCalendar(row.timing.calendar_id) + ' · ' + row.timing.start_min + '…' + (row.timing.start_max || '?')
              : row.at === null
                ? 'Время неизвестно'
                : 'Момент ' + row.at)}{' '}
          · {row.source}
        </small>
      </article>
    );
  }
  return (
    <section>
      <h2>Мир и хронология</h2>
      <p>Сначала добавьте карточки персонажей, мест и предметов. Затем записывайте подтверждённые события и их время. Состояние ниже помогает увидеть, что известно в выбранный момент.</p>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div className="grid-two">
        <section className="panel">
          <h3>Карточки мира</h3>
          <p>Карточки связывают имена и сведения, чтобы проверки могли отличать объекты друг от друга.</p>
          {entities.isLoading && <p role="status">Загружаем карточки…</p>}
          {entities.error && <p role="alert">Не удалось загрузить карточки</p>}
          {entities.data && !list.length && <p>Карточек пока нет. Добавьте первую карточку персонажа, места или предмета.</p>}
          {list.map((e) => (
            <article key={e.id} className="document-row">
              <small>{worldKind(e.kind)}</small>
              <strong>{e.name}</strong>
              {e.description && <p>{e.description}</p>}
            </article>
          ))}
          <form onSubmit={(e) => void submit(e, '/entities')}>
            <label>
              Тип<select name="kind" value={entityKind} onChange={(e) => setEntityKind(e.target.value)}>{options(kinds)}</select>
            </label>
            <label>
              Имя или название
              <input required name="name" maxLength={300} value={entityName} onChange={(e) => setEntityName(e.target.value)} />
            </label>
            <TextSuggestions projectId={projectId} field="Имя или название карточки мира" value={entityName} onSelect={setEntityName} context={kinds[entityKind]} maxLength={300} />
            <label>
              Описание
              <textarea name="description" rows={2} value={entityDescription} onChange={(e) => setEntityDescription(e.target.value)} />
            </label>
            <TextSuggestions projectId={projectId} field="Описание карточки мира" value={entityDescription} onSelect={setEntityDescription} context={[kinds[entityKind], entityName].filter(Boolean).join(': ')} />
            <button className="button" disabled={busy}>
              Добавить карточку
            </button>
          </form>
        </section>
        <section className="panel">
          <h3>Событие мира</h3>
          <p>Запишите изменение, его время и источник. Если время неизвестно, выберите соответствующий вариант.</p>
          {list.length ? (
            <form onSubmit={(e) => void submit(e, '/timeline')}>
              <label>
                Карточка
                <select name="entity_id">
                  {list.map((e) => (
                    <option key={e.id} value={e.id}>
                      {e.name} · {kinds[e.kind]}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Изменение
                <select name="predicate" value={predicate} onChange={(e) => setPredicate(e.target.value)}>
                  {options(predicates)}
                </select>
              </label>
              <label>
                Значение
                <input required name="value" />
              </label>
              <label>
                Слой повествования<select name="layer">{options(layers)}</select>
              </label>
              <StoryTime events={timeline.data ?? []} />
              <label>
                Порядок чтения
                <input type="number" name="reading_order" required={predicate === 'revealed'} />
              </label>
              <label>
                Носитель знания
                <select name="holder_id" defaultValue="">
                  <option value="">Не указан</option>
                  {list
                    .filter((e) => e.kind === 'character')
                    .map((e) => (
                      <option key={e.id} value={e.id}>
                        {e.name}
                      </option>
                    ))}
                </select>
              </label>
              {predicate === 'inferred' && (
                <label>
                  Улика или предыдущее знание
                  <select name="basis_id" required defaultValue="">
                    <option value="">Выберите основание</option>
                    {(timeline.data ?? [])
                      .filter((e) => ['knows', 'inferred', 'holds_clue'].includes(e.predicate))
                      .map((e) => (
                        <option key={e.id} value={e.id}>
                          {name(e.entity_id)} · {e.value}
                        </option>
                      ))}
                  </select>
                </label>
              )}
              <label>
                Авторский источник
                <textarea name="source" required rows={2} />
              </label>
              <button className="button primary" disabled={busy}>
                Записать событие
              </button>
            </form>
          ) : (
            <p>{entities.isLoading ? 'Загружаем карточки…' : entities.error ? 'Сначала загрузите карточки мира.' : 'Сначала создайте карточку мира слева, затем добавьте связанное событие.'}</p>
          )}
        </section>
      </div>
      <section className="panel">
        <h3>Состояние в момент действия</h3>
        <p>Выберите момент в мире и порядок чтения, чтобы увидеть уже записанные сведения. Неопределённые события перечислены отдельно.</p>
        <div className="inline-form">
          <label>
            Календарь
            <input value={calendar} onChange={(e) => setCalendar(e.target.value)} />
          </label>
          <label>
            Момент в мире
            <input type="number" value={stamp} onChange={(e) => setStamp(e.target.value)} />
          </label>
          <label>
            Порядок чтения
            <input type="number" value={reader} onChange={(e) => setReader(e.target.value)} />
          </label>
          <label>
            Слой
            <select value={layer} onChange={(e) => setLayer(e.target.value)}>
              {options(layers)}
            </select>
          </label>
        </div>
        {state.isLoading ? (
          <p role="status">Загружаем состояние…</p>
        ) : state.error ? (
          <p role="alert">Не удалось восстановить состояние</p>
        ) : state.data?.items.length ? (
          state.data.items.map(entry)
        ) : (
          <p>На этот момент нет зарегистрированного состояния.</p>
        )}
        {!!state.data?.uncertain.length && (
          <details>
            <summary>Неопределённые события · {state.data.uncertain.length}</summary>
            {state.data.uncertain.map(entry)}
          </details>
        )}
      </section>
    </section>
  );
}
