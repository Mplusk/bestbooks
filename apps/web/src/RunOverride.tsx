import { useState } from 'react';
import { specialistRoles } from './specialistRoles';
import { useQuery } from '@tanstack/react-query';
import { allModels, api, type Binding, type Provider } from './api';
const roles: Record<string, [string, string][]> = {
  compare: [['regression_reviewer', 'Независимое сравнение версий']],
  quality: [['style_reviewer', 'Литературная оценка по умолчанию'], ...Object.entries(specialistRoles)],
  write: [
    ...Object.entries(specialistRoles),
    ['writer', 'Автор'],
    ['extractor', 'Извлечение фактов'],
    ['continuity_reviewer', 'Проверка канона'],
    ['style_reviewer', 'Проверка стиля'],
    ['editor', 'Редактор'],
    ['regression_reviewer', 'Независимое сравнение версий'],
  ],
  review: [
    ['extractor', 'Извлечение фактов'],
    ['continuity_reviewer', 'Проверка канона'],
    ['style_reviewer', 'Проверка стиля'],
  ],
  plan: [['planner', 'Планировщик']],
  summarize: [['summarizer', 'Краткое содержание']],
};
export function RunOverride({
  kind,
  onChange,
}: {
  kind: string;
  onChange: (override: Record<string, Binding> | null, pending: boolean) => void;
}) {
  const [role, setRole] = useState(''),
    [connection, setConnection] = useState(''),
    [model, setModel] = useState(''),
    [family, setFamily] = useState(''),
    [outputLimit, setOutputLimit] = useState('');
  const providers = useQuery({
    queryKey: ['providers'],
    queryFn: () => api<{ items: Provider[] }>('/providers'),
  });
  const catalog = useQuery({
    queryKey: ['models', connection],
    queryFn: () => allModels(connection),
    enabled: !!connection,
  });
  const provider = providers.data?.items.find((p) => p.id === connection);
  function update(r: string, c: string, m: string, f: string, rawLimit: string) {
    setRole(r);
    setConnection(c);
    setModel(m);
    setFamily(f);
    setOutputLimit(rawLimit);
    const limit = rawLimit === '' ? null : Number(rawLimit);
    const valid = limit === null || (Number.isInteger(limit) && limit >= 16 && limit <= 64000);
    onChange(
      r && c && m && valid
        ? { [r]: { connection_id: c, model: m, family: f || null, ...(limit === null ? {} : { output_limit: limit }) } }
        : null,
      !!r && (!c || !m || !valid),
    );
  }
  return (
    <details>
      <summary>Модель для этого запуска</summary>
      <p className="muted">
        Не меняет сохранённые назначения. Такая настройка не использует квалификацию автоматического принятия.
      </p>
      <label>
        Роль
        <select
          aria-label="Роль для запуска"
          value={role}
          onChange={(e) => update(e.target.value, connection, model, family, '')}
        >
          <option value="">Использовать настройки проекта</option>
          {roles[kind]?.map(([id, name]) => (
            <option key={id} value={id}>
              {name}
            </option>
          ))}
        </select>
      </label>
      {role && (
        <>
          <label>
            Подключение
            <select value={connection} onChange={(e) => update(role, e.target.value, '', '', '')}>
              <option value="">Выберите подключение</option>
              {providers.data?.items
                .filter((p) => p.enabled)
                .map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
            </select>
          </label>
          <label>
            Модель
            <select
              value={model}
              disabled={!connection || catalog.isLoading}
              onChange={(e) => update(role, connection, e.target.value, family, '')}
            >
              <option value="">Выберите модель</option>
              {catalog.data?.items.map((m) => {
                const capability = m.compatibility?.generation;
                return (
                  <option
                    key={m.id}
                    value={m.id}
                    disabled={m.state !== 'available' || capability?.state === 'unsupported'}
                  >
                    {m.id} · {m.state} ·{' '}
                    {capability?.state === 'unsupported'
                      ? capability.reason
                      : 'для запуска нужна успешная проба'}
                  </option>
                );
              })}
            </select>
          </label>
          <label>
            API
            <select value={family} onChange={(e) => update(role, connection, model, e.target.value, outputLimit)}>
              <option value="">По умолчанию</option>
              {provider?.provider === 'openai' ? (
                <option value="responses">Responses</option>
              ) : provider?.provider === 'gemini' ? (
                <>
                  <option value="interactions">Interactions</option>
                  <option value="generateContent">generateContent</option>
                </>
              ) : provider?.provider === 'gigachat' || provider?.provider === 'deepseek' ? <option value="chatCompletions">Chat Completions</option> : null}
            </select>
          </label>
          <label>
            Лимит ответа для запуска, токенов
            <input type="number" min={16} max={64000} step={1} value={outputLimit} disabled={!model}
              placeholder="По умолчанию"
              onChange={(e) => update(role, connection, model, family, e.target.value)} />
          </label>
          {provider?.provider === 'deepseek' && model === 'deepseek-v4-pro' &&
            <p className="muted">DeepSeek Pro делит этот бюджет между рассуждением и итоговым ответом.</p>}
          {catalog.data?.is_stale && <p className="error">Каталог устарел — обновите его перед запуском.</p>}
          {catalog.error && (
            <p className="error" role="alert">
              Не удалось загрузить каталог моделей.
            </p>
          )}
          {(!connection || !model) && (
            <p className="muted">Выберите подключение и модель, чтобы применить замену.</p>
          )}
        </>
      )}
    </details>
  );
}
