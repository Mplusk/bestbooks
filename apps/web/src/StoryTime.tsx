import { useState } from 'react';
type EventChoice = { id: string; value: string };

export function timePayload(form: FormData) {
  const kind = String(form.get('time_kind') || 'legacy');
  if (kind === 'legacy') return {};
  const v = (key: string) => form.get(key) || null;
  const link = form.get('related_event_id');
  const start = v('start_min');
  return {
    at: null,
    timing: {
      time_kind: kind,
      event_shape: form.get('event_shape') || 'instant',
      calendar_id: form.get('calendar_id') || 'story',
      display_label: form.get('display_label') || '',
      start_min: start,
      start_max: kind === 'exact' ? start : v('start_max'),
      end_min: v('end_min'),
      end_max: v('end_max'),
      open_ended: form.has('open_ended'),
      anchor_event_id: v('anchor_event_id'),
      offset_min: v('offset_min'),
      offset_max: v('offset_max'),
      links: link ? [{ kind: form.get('relation_kind'), event_id: link }] : [],
    },
  };
}

export function StoryTime({ events }: { events: EventChoice[] }) {
  const [kind, setKind] = useState('legacy'),
    [shape, setShape] = useState('instant');
  const options = events.map((e) => (
    <option key={e.id} value={e.id}>
      {e.value}
    </option>
  ));
  return (
    <fieldset>
      <legend>Время события</legend>
      <label>
        Способ задания
        <select value={kind} name="time_kind" onChange={(e) => setKind(e.target.value)}>
          <option value="legacy">Момент в основном календаре</option>
          <option value="exact">Точный момент</option>
          <option value="interval">Диапазон возможного начала</option>
          <option value="relative">От другого события</option>
          <option value="unknown">Время неизвестно</option>
        </select>
      </label>
      {kind === 'legacy' ? (
        <label>
          Момент в мире
          <input type="number" step="1" name="at" placeholder="Если известен" />
        </label>
      ) : (
        <>
          <label>
            Календарь
            <input name="calendar_id" defaultValue="story" required />
          </label>
          <label>
            Авторское обозначение
            <input name="display_label" placeholder="Например, второй день плавания" />
          </label>
          {kind === 'relative' && (
            <>
              <label>
                Исходное событие
                <select name="anchor_event_id" required defaultValue="">
                  <option value="">Выберите событие</option>
                  {options}
                </select>
              </label>
              <label>
                Минимальное смещение
                <input type="number" name="offset_min" required />
              </label>
              <label>
                Максимальное смещение
                <input type="number" name="offset_max" required />
              </label>
            </>
          )}
          {(kind === 'exact' || kind === 'interval') && (
            <label>
              {kind === 'exact' ? 'Момент' : 'Начало не раньше'}
              <input type="number" required name="start_min" />
            </label>
          )}
          {kind === 'interval' && (
            <label>
              Начало не позже
              <input type="number" name="start_max" />
            </label>
          )}
          {kind !== 'unknown' && (
            <label>
              Длительность
              <select name="event_shape" value={shape} onChange={(e) => setShape(e.target.value)}>
                <option value="instant">Мгновенное событие</option>
                <option value="duration">Период действия</option>
              </select>
            </label>
          )}
          {shape === 'duration' && kind !== 'unknown' && (
            <>
              <label>
                Окончание не раньше
                <input type="number" name="end_min" />
              </label>
              <label>
                Окончание не позже
                <input type="number" name="end_max" />
              </label>
              <label>
                <input type="checkbox" name="open_ended" /> Действует бессрочно
              </label>
            </>
          )}
          {!!events.length && (
            <details>
              <summary>Связь с другим событием</summary>
              <label>
                Тип связи
                <select name="relation_kind">
                  {Object.entries({
                    before: 'До',
                    after: 'После',
                    during: 'Во время',
                    overlaps: 'Пересекается',
                    causes: 'Вызывает',
                    requires: 'Требует',
                  }).map(([v, l]) => (
                    <option key={v} value={v}>
                      {l}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Связанное событие
                <select name="related_event_id">
                  <option value="">Без связи</option>
                  {options}
                </select>
              </label>
            </details>
          )}
        </>
      )}
    </fieldset>
  );
}
