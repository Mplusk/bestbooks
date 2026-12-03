import { Readiness } from './Readiness';
import { ReplaceModels } from './ReplaceModels';
import { specialistRoles } from './specialistRoles';
import { useQuery } from '@tanstack/react-query';
import { Qualification } from './Qualification';
import { useEffect, useState } from 'react';
import {
  allModels,
  api,
  json,
  type Binding,
  type Fallback,
  type Model,
  type Provider,
  type Routing,
} from './api';
const labels: Record<string, string> = {
  ...specialistRoles,
  architect: 'Архитектор',
  planner: 'Планирование',
  writer: 'Написание',
  extractor: 'Извлечение фактов',
  continuity_reviewer: 'Проверка канона',
  style_reviewer: 'Проверка стиля',
  regression_reviewer: 'Сравнение версий (по умолчанию — модель проверки стиля)',
  editor: 'Редактура',
  summarizer: 'Краткое содержание',
  series_auditor: 'Аудит серии',
  embeddings: 'Поиск по смыслу',
};
const reasonLabels: Record<string, string> = {
  rate_limit: 'Ограничение частоты',
  quota_exhausted: 'Квота исчерпана',
  model_unavailable: 'Модель недоступна',
  permission: 'Нет разрешения',
  schema_unsupported: 'Схема не поддерживается',
};
const blank = (): Fallback => ({
  connection_id: '',
  model: '',
  family: null,
  reasons: ['model_unavailable'],
});
type Props = { initial: Routing; providers: Provider[]; onSaved: () => void };
const sourceLabels: Record<string, string> = {
  workspace: 'Мастерская',
  series: 'Серия',
  book: 'Книга',
  run: 'Запуск',
};
export function RoutingRoles(props: Props) {
  const [project, setProject] = useState(''),
    [book, setBook] = useState('');
  const projects = useQuery({
    queryKey: ['projects'],
    queryFn: () => api<{ id: string; title: string }[]>('/projects'),
  });
  const books = useQuery({
    queryKey: ['routing-books', project],
    queryFn: () => api<{ id: string; title: string }[]>('/projects/' + project + '/books'),
    enabled: !!project,
  });
  const path =
    '/routing?project_id=' +
    encodeURIComponent(project) +
    (book ? '&book_id=' + encodeURIComponent(book) : '');
  const scope = useQuery({
    queryKey: ['routing-scope', project, book],
    queryFn: () => api<Routing>(path),
    enabled: !!project,
  });
  const value = project ? scope.data : props.initial;
  return (
    <>
      <section className="panel">
        <h2>Область назначений</h2>
        <label>
          Серия
          <select
            value={project}
            onChange={(e) => {
              setProject(e.target.value);
              setBook('');
            }}
          >
            <option value="">Вся мастерская</option>
            {projects.data?.map((p) => (
              <option key={p.id} value={p.id}>
                {p.title}
              </option>
            ))}
          </select>
        </label>
        {project && (
          <label>
            Книга
            <select value={book} onChange={(e) => setBook(e.target.value)}>
              <option value="">Вся серия</option>
              {books.data?.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.title}
                </option>
              ))}
            </select>
          </label>
        )}
      </section>
      {value && (
        <RoleEditor
          key={project + '-' + book + '-' + value.version}
          {...props}
          initial={value}
          project={project}
          book={book}
          onSaved={() => {
            props.onSaved();
            if (project) void scope.refetch();
          }}
        />
      )}
      <Readiness key={project + book} project={project} book={book} />
      {project && <Qualification projectId={project} bookId={book || undefined} />}
    </>
  );
}
function RoleEditor({
  initial,
  providers,
  onSaved,
  project,
  book,
}: Props & { project: string; book: string }) {
  const [preset, setPreset] = useState(initial.preset);
  const [bindings, setBindings] = useState<Record<string, Binding>>(initial.bindings);
  const [error, setError] = useState(''),
    [notice, setNotice] = useState(''),
    [cache, setCache] = useState<Record<string, Model[]>>({}),
    [loadErrors, setLoadErrors] = useState<Record<string, string>>({});
  useEffect(() => {
    let active = true;
    for (const p of providers)
      void allModels(p.id)
        .then((r) => {
          if (active) setCache((c) => ({ ...c, [p.id]: r.items }));
        })
        .catch((e) => {
          if (active)
            setLoadErrors((c) => ({ ...c, [p.id]: e instanceof Error ? e.message : 'Каталог недоступен' }));
        });
    return () => {
      active = false;
    };
  }, [providers]);
  const level = book ? 'book' : project ? 'series' : 'workspace';
  const [overridden, setOverridden] = useState<string[]>(
    initial.roles.filter((r) => initial.sources?.[r] === level),
  );
  function update(role: string, next: Binding) {
    setBindings((old) => ({ ...old, [role]: next }));
    setOverridden((old) => (old.includes(role) ? old : [...old, role]));
  }
  function target(role: string, binding: Binding, change: (p: Binding) => void) {
    const provider = providers.find((p) => p.id === binding.connection_id);
    const expected =
      preset === 'custom' || role === 'embeddings'
        ? null
        : role in specialistRoles || ['extractor', 'continuity_reviewer', 'style_reviewer', 'series_auditor', 'regression_reviewer'].includes(role)
          ? preset.split('_').at(-1)
          : preset.split('_')[0];
    const operation =
      role === 'embeddings'
        ? 'embeddings'
        : role === 'writer'
          ? 'stream'
          : role in specialistRoles || ['editor', 'extractor', 'continuity_reviewer', 'style_reviewer', 'series_auditor', 'regression_reviewer'].includes(role)
            ? 'structured'
            : 'text';
    const family = binding.family || (provider?.provider === 'openai' ? 'responses' : provider?.provider === 'gigachat' || provider?.provider === 'deepseek' ? 'chatCompletions' : 'interactions');
    return (
      <div className="binding-fields">
        <label>
          Подключение
          <select
            value={binding.connection_id}
            onChange={(e) => change({ ...binding, connection_id: e.target.value, model: '', family: null })}
          >
            <option value="">Не назначено</option>
            {providers
              .filter((p) => p.enabled)
              .map((p) => (
                <option key={p.id} value={p.id} disabled={!!expected && p.provider !== expected}>
                  {p.name}
                  {expected && p.provider !== expected ? ' · не подходит профилю' : ''}
                </option>
              ))}
          </select>
        </label>
        <label>
          Модель
          <select
            value={binding.model}
            disabled={!binding.connection_id}
            onChange={(e) => change({ ...binding, model: e.target.value })}
          >
            <option value="">Выберите модель</option>
            {binding.model && !cache[binding.connection_id]?.some((m) => m.id === binding.model) && (
              <option value={binding.model}>{binding.model} · отсутствует в каталоге</option>
            )}
            {cache[binding.connection_id]?.map((m) => {
              const probe = m.probes?.[family + '/' + operation]?.result;
              const capability = m.compatibility?.[operation === 'embeddings' ? 'embeddings' : 'generation'];
              const blocked =
                m.state !== 'available' ||
                capability?.state === 'unsupported' ||
                ['permission', 'model_unavailable', 'schema_unsupported'].includes(probe || '');
              return (
                <option key={m.id} value={m.id} disabled={blocked}>
                  {m.id} · {m.state}
                  {capability?.state === 'unsupported'
                    ? ' · ' + capability.reason
                    : probe
                      ? ' · ' + probe
                      : ' · неизвестно, нужна проба'}
                </option>
              );
            })}
          </select>
        </label>
        <label>
          API
          <select
            value={binding.family ?? ''}
            disabled={!provider}
            onChange={(e) => change({ ...binding, family: e.target.value || null })}
          >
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
        {role !== 'embeddings' && role !== 'series_auditor' && (
          <label style={{ gridColumn: '1 / -1' }}>
            Лимит ответа, токенов
            <input
              type="number"
              min={16}
              max={64000}
              step={1}
              placeholder="Общий лимит"
              value={binding.output_limit ?? ''}
              onChange={(e) =>
                change({ ...binding, output_limit: e.target.value === '' ? null : e.target.valueAsNumber })
              }
            />
            <small>
              Для задач ИИ и литературной проверки глав. Действует предел модели. Большой ответ может
              стоить дороже и оставлять меньше места для текста.
            </small>
          </label>
        )}
        {binding.connection_id && loadErrors[binding.connection_id] && (
          <p role="alert" className="error">
            Каталог: {loadErrors[binding.connection_id]}
          </p>
        )}
        {binding.model &&
          cache[binding.connection_id] &&
          !cache[binding.connection_id].some((m) => m.id === binding.model) && (
            <p className="error">Назначенная модель не найдена в каталоге.</p>
          )}
        <span className="sr-only">Роль: {labels[role] || role}</span>
      </div>
    );
  }
  return (
    <section className="panel">
      <div className="section-head">
        <div>
          <h2>Назначения ролей</h2>
          <p>Профиль ограничивает выбор провайдеров. Сохранение назначений не запускает генерацию.</p>
          <p>По умолчанию литературную оценку и сравнение выполняет модель проверки стиля. Назначьте для сравнения модель, независимую от редактора.</p>
          <p>Каждый назначенный профильный специалист добавляет отдельный платный вызов при оценке сцены и после правок. Итог подводит модель итогового заключения, затем по приоритету литературный критик или модель проверки стиля. Если назначены и критик, и итоговая модель, они работают последовательно.</p>
        </div>
      </div>
      <label>
        Профиль
        <select value={preset} onChange={(e) => setPreset(e.target.value)}>
          {initial.presets.map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </select>
      </label>
      <ReplaceModels bindings={bindings} cache={cache} labels={labels} change={update} />
      <div className="role-list">
        {initial.roles.map((role) => {
          const binding = bindings[role] ?? { connection_id: '', model: '', fallbacks: [] };
          return (
            <details className="role-detail" key={role}>
              <summary>
                {labels[role] || role} <span>{binding.model || 'Не назначено'}</span>
              </summary>
              <p className="muted">
                {overridden.includes(role)
                  ? 'Собственное назначение'
                  : 'Источник: ' + (sourceLabels[initial.sources?.[role] || ''] || 'не назначено')}
              </p>
              {target(role, binding, (next) => update(role, next))}
              {project && overridden.includes(role) && (
                <button
                  className="button"
                  onClick={() => setOverridden((old) => old.filter((r) => r !== role))}
                >
                  Наследовать после сохранения
                </button>
              )}
              <h3>Разрешённые резервные модели</h3>
              {(binding.fallbacks ?? []).map((fb, index) => (
                <div className="fallback" key={index}>
                  {target(role, fb, (next) => {
                    const fallbacks = [...(binding.fallbacks ?? [])];
                    fallbacks[index] = { ...fb, ...next };
                    update(role, { ...binding, fallbacks });
                  })}
                  <fieldset>
                    <legend>Причины переключения</legend>
                    {Object.entries(reasonLabels).map(([v, l]) => (
                      <label className="check-line" key={v}>
                        <input
                          type="checkbox"
                          checked={fb.reasons.includes(v)}
                          onChange={(e) => {
                            const fallbacks = [...(binding.fallbacks ?? [])];
                            fallbacks[index] = {
                              ...fb,
                              reasons: e.target.checked
                                ? [...fb.reasons, v]
                                : fb.reasons.filter((x) => x !== v),
                            };
                            update(role, { ...binding, fallbacks });
                          }}
                        />
                        {l}
                      </label>
                    ))}
                  </fieldset>
                  <button
                    type="button"
                    className="button"
                    onClick={() =>
                      update(role, {
                        ...binding,
                        fallbacks: (binding.fallbacks ?? []).filter((_, i) => i !== index),
                      })
                    }
                  >
                    Убрать резервную модель
                  </button>
                </div>
              ))}
              <button
                type="button"
                className="button"
                disabled={(binding.fallbacks ?? []).length >= 4}
                onClick={() =>
                  update(role, { ...binding, fallbacks: [...(binding.fallbacks ?? []), blank()] })
                }
              >
                Добавить резервную модель
              </button>
            </details>
          );
        })}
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
      <button
        className="button primary"
        onClick={async () => {
          setError('');
          setNotice('');
          try {
            const valid = Object.fromEntries(
              Object.entries(bindings).filter(
                ([role, v]) => v.connection_id && v.model && (!project || overridden.includes(role)),
              ),
            );
            for (const b of Object.values(valid)) {
              for (const target of [b, ...(b.fallbacks ?? [])]) {
                const limit = target.output_limit;
                if (limit != null && (!Number.isInteger(limit) || limit < 16 || limit > 64000))
                  throw new Error('Укажите целое число токенов от 16 до 64 000 или оставьте поле пустым.');
              }
              if (b.fallbacks?.some((f) => !f.connection_id || !f.model || !f.reasons.length))
                throw new Error('Для каждой резервной модели выберите подключение, модель и причину.');
            }
            await api(
              '/routing',
              json({ project_id: project || null, book_id: book || null, preset, bindings: valid }, 'PUT'),
            );
            setNotice('Назначения сохранены.');
            onSaved();
          } catch (e) {
            setError(e instanceof Error ? e.message : 'Не удалось сохранить назначения');
          }
        }}
      >
        Сохранить назначения
      </button>
    </section>
  );
}
