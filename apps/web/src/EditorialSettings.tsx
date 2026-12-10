import { Qualification } from './Qualification';
import { specialistRoles } from './specialistRoles';
import { QualityFields, qualityValues, type QualityPolicy } from './QualityPolicy';
import { useEffect, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';
type Policy = QualityPolicy & {
  mode: string;
  repair_rounds: number;
  chapter_audit_interval: number;
  minor_details: string;
  lqe_allow_sparse_canon?: boolean;
  autopilot_ignore_minor_warnings?: boolean;
};
type Limits = {
  context_tokens: number;
  max_scenes: number;
  call_concurrency: number;
  network_attempts: number;
  writer_output: number;
  review_output: number;
};
type Versioned<T> = { version: number; values: T };
const roles: Record<string, string> = {
  ...specialistRoles,
  architect: 'Архитектор',
  planner: 'Планирование',
  writer: 'Написание',
  extractor: 'Извлечение фактов',
  continuity_reviewer: 'Проверка канона',
  style_reviewer: 'Проверка стиля',
  regression_reviewer: 'Независимое сравнение версий',
  editor: 'Редактура',
  summarizer: 'Краткое содержание',
  series_auditor: 'Аудит серии',
};
export function EditorialSettings() {
  const qc = useQueryClient();
  const [error, setError] = useState(''),
    [notice, setNotice] = useState(''),
    [busy, setBusy] = useState(false),
    [role, setRole] = useState('writer'),
    [instruction, setInstruction] = useState('');
  const policies = useQuery({
    queryKey: ['policies'],
    queryFn: () => api<Versioned<Policy>>('/settings/policies'),
  });
  const limits = useQuery({
    queryKey: ['limits'],
    queryFn: () => api<Versioned<Limits>>('/settings/technical-limits'),
  });
  const prompts = useQuery({
    queryKey: ['prompts'],
    queryFn: () => api<Versioned<Record<string, string>>>('/settings/prompts'),
  });
  useEffect(() => setInstruction(prompts.data?.values[role] ?? ''), [prompts.data, role]);
  async function save(path: string, body: unknown, key: string) {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const result = await api<Versioned<unknown>>('/settings/' + path, json(body, 'PUT'));
      await qc.invalidateQueries({ queryKey: [key] });
      setNotice(`Сохранена версия ${result.version}. Новые настройки применяются к будущим запускам.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось сохранить');
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="page">
      <div className="page-heading">
        <div>
          <div className="crumb">Мастерская / Настройки</div>
          <h1>Параметры работы</h1>
          <p>Политики, технические ограничения и инструкции редакционных ролей.</p>
        </div>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      <Qualification />
      <div className="settings-layout">
        <section className="panel">
          <h2>Политика работы</h2>
          {policies.error ? (
            <p className="error">Не удалось загрузить настройки.</p>
          ) : !policies.data ? (
            <p>Загрузка…</p>
          ) : (
            <form
              key={policies.data.version}
              onSubmit={(e) => {
                e.preventDefault();
                const f = new FormData(e.currentTarget);
                void save(
                  'policies',
                  {
                    mode: f.get('mode'),
                    repair_rounds: Number(f.get('repair_rounds')),
                    chapter_audit_interval: Number(f.get('chapter_audit_interval')),
                    minor_details: f.get('minor_details'),
                    lqe_allow_sparse_canon: f.get('lqe_allow_sparse_canon') === 'on',
                    autopilot_ignore_minor_warnings: f.get('autopilot_ignore_minor_warnings') === 'on',
                    ...qualityValues(f),
                  },
                  'policies',
                );
              }}
            >
              <p className="muted">Текущая версия: {policies.data.version}</p>
              <label>
                Режим
                <select name="mode" defaultValue={policies.data.values.mode}>
                  <option value="manual">Ручной</option>
                  <option value="assisted">Сопровождаемый</option>
                  <option value="autopilot">Автопилот</option>
                </select>
              </label>
              <label>
                Максимум этапов редактора за запуск
                <input
                  type="number"
                  name="repair_rounds"
                  min={0}
                  max={3}
                  required
                  defaultValue={Math.min(3, policies.data.values.repair_rounds)}
                />
              </label>
              <p className="muted">
                Не более трёх этапов редактора в одном запуске, включая неудачные этапы. Это не лимит сетевых запросов; новый запуск получает отдельный предел.
              </p>
              {policies.data.values.repair_rounds > 3 && (
                <p className="notice">
                  Ранее было сохранено значение {policies.data.values.repair_rounds}; сейчас применяется максимум 3. При сохранении будет записано указанное выше значение.
                </p>
              )}
              <label>
                Интервал аудита глав
                <input
                  type="number"
                  name="chapter_audit_interval"
                  min={1}
                  max={20}
                  defaultValue={policies.data.values.chapter_audit_interval}
                />
              </label>
              <p className="muted">
                Автопилот может принять главу после положительного аудита и квалификации всех её запусков. В
                сопровождаемом режиме главу утверждает автор.
              </p>
              <label>
                Небольшие новые детали
                <select name="minor_details" defaultValue={policies.data.values.minor_details}>
                  <option value="propose">Предлагать автору</option>
                  <option value="allow_after_review">Разрешать после проверки</option>
                </select>
              </label>
              <p className="muted">Литературный профиль действует во всей мастерской. После изменения правил потребуется обновить проверки.</p>
              <label>
                <input
                  type="checkbox"
                  name="lqe_allow_sparse_canon"
                  defaultChecked={Boolean(policies.data.values.lqe_allow_sparse_canon)}
                />{' '}
                Разрешать ранний старт LQE без накопленного канона
              </label>
              <label>
                <input
                  type="checkbox"
                  name="autopilot_ignore_minor_warnings"
                  defaultChecked={Boolean(policies.data.values.autopilot_ignore_minor_warnings)}
                />{' '}
                Автопилот: не останавливать главу на мягких minor-замечаниях
              </label>
              <QualityFields values={policies.data.values} />
              <button className="button primary" disabled={busy}>
                Сохранить политику
              </button>
            </form>
          )}
        </section>
        <section className="panel">
          <h2>Технические ограничения</h2>
          {limits.error ? (
            <p className="error">Не удалось загрузить ограничения.</p>
          ) : !limits.data ? (
            <p>Загрузка…</p>
          ) : (
            <form
              key={limits.data.version}
              onSubmit={(e) => {
                e.preventDefault();
                const f = new FormData(e.currentTarget);
                const keys = [
                  'context_tokens',
                  'max_scenes',
                  'call_concurrency',
                  'network_attempts',
                  'writer_output',
                  'review_output',
                ];
                void save(
                  'technical-limits',
                  Object.fromEntries(keys.map((k) => [k, Number(f.get(k))])),
                  'limits',
                );
              }}
            >
              <p className="muted">
                Текущая версия: {limits.data.version}. Сцены ограничивают кампанию; настройки будущих вызовов
                фиксируются при запуске.
              </p>
              {(
                [
                  ['context_tokens', 'Контекст, токенов', 1024, 1048576],
                  ['max_scenes', 'Сцен в кампании', 1, 20],
                  ['call_concurrency', 'Одновременных запросов', 1, 2],
                  ['network_attempts', 'Сетевых попыток', 1, 3],
                  ['writer_output', 'Токенов ответа писателя', 128, 128000],
                  ['review_output', 'Токенов ответа проверяющего', 128, 128000],
                ] as const
              ).map(([key, label, min, max]) => (
                <label key={key}>
                  {label}
                  <input
                    type="number"
                    required
                    name={key}
                    min={min}
                    max={max}
                    defaultValue={limits.data!.values[key]}
                  />
                </label>
              ))}
              <button className="button primary" disabled={busy}>
                Сохранить ограничения
              </button>
            </form>
          )}
        </section>
      </div>
      <section className="panel search-panel">
        <h2>Инструкции ролей</h2>
        <p className="muted">
          Версия инструкций: {prompts.data?.version ?? '—'}. Существующие запуски сохраняют свой снимок.
        </p>
        {prompts.error && <p className="error">Не удалось загрузить инструкции.</p>}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void save('prompts', { role, instruction }, 'prompts');
          }}
        >
          <label>
            Роль
            <select
              value={role}
              onChange={(e) => {
                setRole(e.target.value);
                setInstruction(prompts.data?.values[e.target.value] ?? '');
              }}
            >
              {Object.entries(roles).map(([key, name]) => (
                <option key={key} value={key}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <label>
            Дополнительная инструкция
            <textarea
              rows={5}
              maxLength={8000}
              value={instruction}
              onChange={(e) => setInstruction(e.target.value)}
              placeholder="Уточнение для новых задач этой роли"
            />
          </label>
          <button className="button" disabled={busy}>
            Сохранить инструкцию
          </button>
        </form>
      </section>
    </div>
  );
}
