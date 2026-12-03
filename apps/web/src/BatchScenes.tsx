import { useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { api, json, type Routing, type Scene } from './api';
import { specialistRoles } from './specialistRoles';

type Item = Pick<Scene, 'id' | 'title' | 'revision_id' | 'text' | 'status'>;
type Entry = { scene: Item; instructions: string; key: string; job?: string; error?: string };
const reviewRoles: Record<string, string> = {
  extractor: 'Извлечение фактов',
  continuity_reviewer: 'Канон',
  style_reviewer: 'Стиль',
};

export function BatchScenes({ project, book, scenes }: { project: string; book: string; scenes: Item[] }) {
  const client = useQueryClient();
  const [kind, setKind] = useState('review');
  const [common, setCommon] = useState('');
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [selected, select] = useState<string[]>([]);
  const [batch, setBatch] = useState<Entry[]>([]);
  const [busy, setBusy] = useState(false);
  const sending = useRef(false);
  const available = scenes.filter((s) => s.revision_id && s.text?.trim());
  const chosen = available.filter((s) => selected.includes(s.id));
  const instructions = (id: string) => [common.trim(), notes[id]?.trim()].filter(Boolean).join('\n\n');
  const tooLong = chosen.some((s) => instructions(s.id).length > 8000);
  const routing = useQuery({
    queryKey: ['routing-scope', project, book],
    queryFn: () =>
      api<Routing>(
        '/routing?project_id=' + encodeURIComponent(project) + '&book_id=' + encodeURIComponent(book),
      ),
    enabled: !!batch.length,
  });
  const bindings = routing.data?.bindings ?? {};
  const experts = Object.keys(specialistRoles).filter((role) => bindings[role]);
  const roles =
    kind === 'review'
      ? Object.keys(reviewRoles)
      : [...experts, ...(bindings.final_reviewer || bindings.literary_critic ? [] : ['style_reviewer'])];
  const verifierRoles = ['continuity_reviewer', 'style_reviewer', 'regression_reviewer', 'writer'].filter((role) => bindings[role]);
  const remaining = batch.filter((row) => !row.job);
  const missing = roles.some((role) => !bindings[role]);
  async function launch() {
    if (sending.current) return;
    sending.current = true;
    setBusy(true);
    try {
      for (const row of remaining) {
        let result: Pick<Entry, 'job' | 'error'>;
        try {
          const task = await api<{ id: string }>('/jobs', {
            ...json({
              project_id: project,
              scene_id: row.scene.id,
              expected_book_id: book,
              expected_revision_id: row.scene.revision_id,
              kind,
              instructions: row.instructions,
            }),
            headers: { 'Idempotency-Key': row.key },
          });
          result = { job: task.id, error: undefined };
        } catch (e) {
          result = { error: e instanceof Error ? e.message : 'Не удалось подтвердить запуск' };
        }
        setBatch((old) => old.map((item) => (item.key === row.key ? { ...item, ...result } : item)));
      }
    } finally {
      sending.current = false;
      setBusy(false);
      void client.invalidateQueries({ queryKey: ['jobs'] });
      void client.invalidateQueries({ queryKey: ['scenes', project, book] });
    }
  }
  return (
    <details>
      <summary>Проверить несколько сцен</summary>
      <p>
        Основная ветка. Проверки сохраняют отчёты. Текст и канон остаются без изменений, принятие сцен
        выполняется отдельно.
      </p>
      {!batch.length ? (
        <>
          <label>
            Вид проверки
            <select value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="review">Факты, канон и стиль</option>
              <option value="quality">Литературное качество (LQE)</option>
            </select>
          </label>
          <label>
            Общие указания
            <textarea value={common} maxLength={8000} onChange={(e) => setCommon(e.target.value)} />
          </label>
          <button
            type="button"
            className="button"
            onClick={() => select(chosen.length === available.length ? [] : available.map((s) => s.id))}
          >
            {chosen.length === available.length ? 'Снять выбор' : 'Выбрать все с текстом'}
          </button>
          {scenes.map((s) => (
            <div key={s.id}>
              <label className="check-line">
                <input
                  type="checkbox"
                  checked={chosen.includes(s)}
                  disabled={!available.includes(s)}
                  onChange={(e) =>
                    select(e.target.checked ? [...selected, s.id] : selected.filter((id) => id !== s.id))
                  }
                />
                {s.title} ·{' '}
                {!available.includes(s) ? 'нет текста' : s.status === 'accepted' ? 'принята' : 'черновик'}
              </label>
              {chosen.includes(s) && (
                <label>
                  Указания для «{s.title}»
                  <textarea
                    value={notes[s.id] ?? ''}
                    maxLength={8000}
                    onChange={(e) => setNotes({ ...notes, [s.id]: e.target.value })}
                  />
                </label>
              )}
            </div>
          ))}
          {tooLong && (
            <p role="alert">Сократите указания до 8000 символов на сцену вместе с общим текстом.</p>
          )}
          <button
            type="button"
            className="button"
            disabled={!chosen.length || tooLong}
            onClick={() =>
              setBatch(
                chosen.map((scene) => ({
                  scene,
                  instructions: instructions(scene.id),
                  key: crypto.randomUUID(),
                })),
              )
            }
          >
            Проверить параметры ({chosen.length})
          </button>
        </>
      ) : (
        <>
          <h3>{kind === 'review' ? 'Факты, канон и стиль' : 'Литературное качество (LQE)'}</h3>
          <p>
            Выбрано сцен — {batch.length}. Каждая получит отдельную задачу. Оставьте страницу открытой до
            окончания отправки.
          </p>
          {routing.error ? (
            <p role="alert">{routing.error.message}</p>
          ) : !routing.data ? (
            <p>Загружаю назначения моделей…</p>
          ) : (
            <>
              <ul>
                {roles.map((role) => (
                  <li key={role}>
                    {specialistRoles[role] ?? reviewRoles[role]} —{' '}
                    {bindings[role]?.model ?? 'назначьте модель'}
                  </li>
                ))}
              </ul>
              {kind === 'quality' && <p>Дополнительная независимая оценка: система выберет подходящую другую модель из назначений {verifierRoles.map((role) => bindings[role].model).join(', ') || 'нет доступных назначений'}. Сервер проверит независимость перед запуском.</p>}
              <p>
                Плановых вызовов ИИ — {(roles.length + (kind === 'quality' ? 1 : 0)) * remaining.length} для оставшихся сцен при текущих
                назначениях. Повторы и резервные модели могут увеличить расходы. Стоимость зависит от тарифов
                и числа токенов, точная сумма недоступна.
              </p>
            </>
          )}
          <ol aria-live="polite">
            {batch.map((row) => (
              <li key={row.key}>
                <strong>{row.scene.title}</strong> · версия{' '}
                <code style={{ overflowWrap: 'anywhere' }}>{row.scene.revision_id}</code>
                {row.instructions && (
                  <p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{row.instructions}</p>
                )}
                {row.job && <p>Задача зарегистрирована · {row.job}</p>}
                {row.error && <p role="alert">{row.error}</p>}
              </li>
            ))}
          </ol>
          {!!remaining.length && (
            <button
              type="button"
              className="button"
              disabled={busy || routing.isFetching || !!routing.error || missing}
              onClick={() => void launch()}
            >
              {busy
                ? 'Отправляю…'
                : remaining.some((row) => row.error)
                  ? 'Повторить неподтверждённые'
                  : 'Подтвердить и запустить'}
            </button>
          )}
          <button
            type="button"
            className="button"
            disabled={busy}
            onClick={() => {
              select(remaining.map((row) => row.scene.id));
              setBatch([]);
            }}
          >
            Вернуться к выбору
          </button>
          {!busy && <Link to={'/runs?project=' + encodeURIComponent(project)}>Задачи ИИ</Link>}
        </>
      )}
    </details>
  );
}
