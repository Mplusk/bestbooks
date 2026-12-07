import { Readiness } from './Readiness';
import { OllamaLiteraryProfile } from './OllamaLiteraryProfile';
import { ReplaceModels } from './ReplaceModels';
import { specialistRoles } from './specialistRoles';
import { providerOptions } from './providerOptions';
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
type Props = { initial: Routing; providers: Provider[]; onSaved: () => void; initialProject?: string };
const sourceLabels: Record<string, string> = {
  workspace: 'Мастерская',
  series: 'Серия',
  book: 'Книга',
  run: 'Запуск',
};
export function RoutingRoles(props: Props) {
  const [project, setProject] = useState(props.initialProject ?? ''),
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
      {project && !book && <OllamaLiteraryProfile key={project} project={project} providers={props.providers} onSaved={() => {
        props.onSaved();
        void scope.refetch();
      }} />}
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
      <Readiness key={`readiness-${project}-${book}`} project={project} book={book} />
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
  const [wizardOpen, setWizardOpen] = useState(false);
  const [wizardStep, setWizardStep] = useState(1);
  const [wizardPreset, setWizardPreset] = useState(initial.preset);
  const [wizardRole, setWizardRole] = useState('');
  const [wizardBinding, setWizardBinding] = useState<Binding>({ connection_id: '', model: '', fallbacks: [] });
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
  const [disabledSpecialists, setDisabledSpecialists] = useState(initial.disabled_specialists ?? []);
  function update(role: string, next: Binding) {
    setBindings((old) => ({ ...old, [role]: next }));
    setOverridden((old) => (old.includes(role) ? old : [...old, role]));
    setDisabledSpecialists((old) => old.filter((r) => r !== role));
  }
  function requiredProvider(role: string, selectedPreset: string) {
    return selectedPreset === 'custom' || role === 'embeddings'
      ? null
      : role in specialistRoles || ['extractor', 'continuity_reviewer', 'style_reviewer', 'series_auditor', 'regression_reviewer'].includes(role)
        ? selectedPreset.split('_').at(-1)
        : selectedPreset.split('_')[0];
  }
  function target(role: string, binding: Binding, change: (p: Binding) => void, selectedPreset = preset) {
    const provider = providers.find((p) => p.id === binding.connection_id);
    const expected = requiredProvider(role, selectedPreset);
    const operation =
      role === 'embeddings'
        ? 'embeddings'
        : role === 'writer'
          ? 'stream'
          : role in specialistRoles || ['editor', 'extractor', 'continuity_reviewer', 'style_reviewer', 'series_auditor', 'regression_reviewer'].includes(role)
            ? 'structured'
            : 'text';
    const families = provider ? providerOptions[provider.provider].families : [];
    const family = binding.family || families[0]?.[0] || 'interactions';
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
              const entry = m.probes?.[family + '/' + operation];
              const probe = entry && typeof entry === 'object' ? entry.result : undefined;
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
            {families.map(([id, label]) => <option value={id} key={id}>{label}</option>)}
          </select>
        </label>
        {role !== 'embeddings' && role !== 'series_auditor' && (
          <label style={{ gridColumn: '1 / -1' }}>
            Лимит ответа, токенов
            <input
              type="number"
              min={16}
              max={128000}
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
      <button type="button" className="button" onClick={() => {
        setWizardPreset(preset);
        setWizardStep(1);
        setWizardRole('');
        setWizardBinding({ connection_id: '', model: '', fallbacks: [] });
        setWizardOpen((open) => !open);
      }}>
        {wizardOpen ? 'Закрыть мастер' : 'Настроить роль пошагово'}
      </button>
      {wizardOpen && (
        <div className="panel" aria-label="Мастер назначения роли">
          <h3>Настройка роли · шаг {wizardStep} из 3</h3>
          {wizardStep === 1 && <>
            <p>Выберите профиль и роль. Профиль определяет, какие подключения доступны.</p>
            <label>Профиль для мастера
              <select value={wizardPreset} onChange={(e) => setWizardPreset(e.target.value)}>
                {initial.presets.map((p) => <option key={p} value={p}>{p === 'custom' ? 'Свободный выбор моделей (custom)' : p}</option>)}
              </select>
            </label>
            <p className="muted">Чтобы назначить Ollama Cloud или сочетать разные подключения, выберите свободный профиль. Остальные профили ограничивают провайдеров по ролям.</p>
            <label>Какую роль настроить
              <select value={wizardRole} onChange={(e) => {
                const role = e.target.value;
                setWizardRole(role);
                setWizardBinding(bindings[role] ? { ...bindings[role], fallbacks: [...(bindings[role].fallbacks ?? [])] } : { connection_id: '', model: '', fallbacks: [] });
              }}>
                <option value="">Выберите роль</option>
                {initial.roles.map((role) => <option key={role} value={role}>{labels[role] || role}</option>)}
              </select>
            </label>
            <button type="button" className="button" disabled={!wizardRole} onClick={() => setWizardStep(2)}>Далее к выбору модели</button>
          </>}
          {wizardStep === 2 && <>
            <p>Выберите подключение и модель для роли «{labels[wizardRole] || wizardRole}». Если нужной модели нет, обновите каталог в разделе подключений.</p>
            {target(wizardRole, wizardBinding, setWizardBinding, wizardPreset)}
            <p className="muted">Для назначения нужна успешная проверка требуемой операции в разделе подключений. Сам выбор модели проверку не запускает.</p>
            {!!requiredProvider(wizardRole, wizardPreset) && !!wizardBinding.connection_id && providers.find((p) => p.id === wizardBinding.connection_id)?.provider !== requiredProvider(wizardRole, wizardPreset) && <p role="alert">Это подключение не соответствует выбранному профилю. Выберите подходящее подключение или вернитесь к свободному профилю.</p>}
            <button type="button" className="button" onClick={() => setWizardStep(1)}>Назад</button>{' '}
            <button type="button" className="button" disabled={!wizardBinding.connection_id || !wizardBinding.model || (!!requiredProvider(wizardRole, wizardPreset) && providers.find((p) => p.id === wizardBinding.connection_id)?.provider !== requiredProvider(wizardRole, wizardPreset))} onClick={() => setWizardStep(3)}>Проверить выбор</button>
          </>}
          {wizardStep === 3 && <>
            <p>Профиль {wizardPreset}, роль {labels[wizardRole] || wizardRole}, подключение {providers.find((p) => p.id === wizardBinding.connection_id)?.name}, модель {wizardBinding.model}.</p>
            <p>Изменения попадут в форму ниже. Для применения нажмите «Сохранить назначения». Другие роли останутся в форме, но при смене профиля проверьте, что они ему соответствуют.</p>
            <button type="button" className="button" onClick={() => setWizardStep(2)}>Назад</button>{' '}
            <button type="button" className="button" onClick={() => {
              setPreset(wizardPreset);
              update(wizardRole, wizardBinding);
              setWizardOpen(false);
              setNotice('Выбор добавлен в форму. Проверьте остальные роли и сохраните назначения.');
            }}>Применить к форме</button>
          </>}
        </div>
      )}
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
          const disabled = disabledSpecialists.includes(role);
          return (
            <details className="role-detail" key={role}>
              <summary>
                {labels[role] || role} <span>{disabled ? 'Отключено для книги' : binding.model || 'Не назначено'}</span>
              </summary>
              {book && role in specialistRoles && (
                <label className="check-line">
                  <input type="checkbox" checked={disabled}
                    onChange={(e) => setDisabledSpecialists((old) => e.target.checked
                      ? [...old, role] : old.filter((r) => r !== role))} />
                  Пропустить дополнительную проверку для этой книги
                </label>
              )}
              {!disabled && <>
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
              </>}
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
                ([role, v]) => v.connection_id && v.model && !disabledSpecialists.includes(role)
                  && (!project || overridden.includes(role)),
              ),
            );
            for (const b of Object.values(valid)) {
              for (const target of [b, ...(b.fallbacks ?? [])]) {
                const limit = target.output_limit;
                if (limit != null && (!Number.isInteger(limit) || limit < 16 || limit > 128000))
                  throw new Error('Укажите целое число токенов от 16 до 128 000 или оставьте поле пустым.');
              }
              if (b.fallbacks?.some((f) => !f.connection_id || !f.model || !f.reasons.length))
                throw new Error('Для каждой резервной модели выберите подключение, модель и причину.');
            }
            await api(
              '/routing',
              json({ project_id: project || null, book_id: book || null, preset, bindings: valid,
                ...(book ? { disabled_specialists: disabledSpecialists } : {}) }, 'PUT'),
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
