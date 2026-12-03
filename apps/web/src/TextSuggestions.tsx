import { useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api, json, type Routing, type Provider } from './api';

type Props = {
  field: string;
  value: string;
  onSelect: (value: string) => void;
  context?: string;
  projectId?: string | null;
  bookId?: string | null;
  maxLength?: number;
};

type Result = { id: string; status: string; phase: string; context_current?: boolean; input?: {field: string; current: string; context: string; project_id: string | null; book_id: string | null; instructions: string; count: number}; error?: string | null; variants?: string[]; model?: string; provider?: string; review_model?: string; review_provider?: string; transport?: string; verdicts?: { index: number; status: string; reason: string }[] };

/** Suggestions stay in the form until the author separately saves it. */
export function TextSuggestions({ field, value, onSelect, context = '', projectId, bookId, maxLength }: Props) {
  const [open, setOpen] = useState(false);
  const [instructions, setInstructions] = useState('');
  const [count, setCount] = useState(3);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const storageKey = 'bookfactory:suggestions:' + encodeURIComponent(field);
  const [task, setTask] = useState<string | null>(() => { try { return localStorage.getItem(storageKey); } catch { return null; } });
  const pending = useRef(false);
  const key = useRef<{ signature: string; value: string } | null>(null);
  const signature = JSON.stringify([field, value, context, projectId ?? null, bookId ?? null, instructions, count]);
  const latest = useRef(signature);
  latest.current = signature;
  const params = new URLSearchParams();
  if (projectId) params.set('project_id', projectId);
  if (bookId) params.set('book_id', bookId);
  const routing = useQuery({
    queryKey: ['suggestion-routing', projectId, bookId],
    queryFn: () => api<Routing>('/routing' + (params.size ? '?' + params.toString() : '')),
    enabled: open,
    retry: false,
  });
  const connections = useQuery({
    queryKey: ['suggestion-providers'], queryFn: () => api<{items: Provider[]}>('/providers'),
    enabled: open, retry: false,
  });
  const model = routing.data?.bindings?.planner ?? routing.data?.bindings?.writer;
  const reviewer = routing.data?.bindings?.style_reviewer;
  const connectionName = (id: string) => {
    const c = connections.data?.items.find((item) => item.id === id);
    return c ? `${c.name} (${c.provider})` : 'подключение недоступно';
  };
  const role = routing.data?.bindings?.planner ? 'планирование' : 'написание';
  const details = useQuery({
    queryKey: ['text-suggestions-task', task],
    queryFn: () => api<Result>('/text-suggestions/by-key/' + encodeURIComponent(task!)),
    enabled: open && !!task, retry: false,
    refetchInterval: (q) => ['queued', 'running'].includes(q.state.data?.status || '') ? 2000 : false,
  });
  const result = details.data?.status === 'succeeded' ? details.data : null;
  const approvedIndices = result?.verdicts?.filter((v) => v.status === 'PASS').map((v) => v.index) ?? [];
  const working = busy || (!!task && !details.error && !['succeeded', 'failed', 'unknown_remote_outcome'].includes(details.data?.status || ''));
  const input = details.data?.input;
  const source = input ? JSON.stringify([input.field, input.current, input.context, input.project_id, input.book_id, input.instructions, input.count]) : '';
  const stale = !!details.data && (!input || details.data.context_current !== true || source !== signature);
  const tooLong = value.length > 8000 || context.length > 8000;

  async function generate() {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError('');
    const snapshot = signature;
    if (task && details.data && ['succeeded', 'failed', 'unknown_remote_outcome'].includes(details.data.status)) key.current = null;
    setTask(null);
    if (!key.current && task && !details.data) key.current = { signature: snapshot, value: task };
    if (!key.current || key.current.signature !== snapshot) key.current = { signature: snapshot, value: crypto.randomUUID() };
    try { localStorage.setItem(storageKey, key.current.value); } catch {
      setError('Не удалось сохранить ключ задачи в браузере. Включите хранилище сайта и попробуйте снова: без него нельзя восстановить результат после перезагрузки.');
      pending.current = false;
      setBusy(false);
      return;
    }
    try {
      await api<Result>('/text-suggestions', { ...json({
        project_id: projectId || null,
        book_id: bookId || null,
        field, current: value, context, instructions, count,
      }), headers: { 'Idempotency-Key': key.current.value } });
      setTask(key.current.value);
    } catch (e) {
      setTask(key.current.value);
      setError((e instanceof Error ? e.message : 'Не удалось подготовить варианты.') + ' Если связь прервалась, результат запроса может быть неизвестен, а повторный запрос может быть платным.');
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  async function selectVariant(variant: string) {
    if (!task || stale || pending.current) return;
    pending.current = true;
    setBusy(true);
    try {
      const current = await api<Result>('/text-suggestions/by-key/' + encodeURIComponent(task));
      const original = current.input;
      const saved = original && JSON.stringify([original.field, original.current, original.context, original.project_id, original.book_id, original.instructions, original.count]);
      if (current.status !== 'succeeded' || !current.context_current || saved !== latest.current || !current.variants?.includes(variant)) {
        setError('Контекст изменился. Обновите варианты перед выбором.');
        return;
      }
      onSelect(variant);
    } catch {
      setError('Не удалось проверить актуальность варианта. Повторите выбор после восстановления связи.');
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return (
    <div className="text-suggestions">
      <button type="button" className="button" onClick={() => setOpen(!open)} aria-expanded={open}>
        {open ? 'Скрыть варианты ИИ' : 'Предложить варианты'}
      </button>
      {open && <div>
        <p>Две модели получат текст, контекст и указания, а также названия и описания проекта и книги. Оба запроса могут быть платными. Проверка не охватывает весь канон.</p>
        {routing.isLoading && <p>Загружаем назначение модели…</p>}
        {routing.error && <p role="alert">Не удалось загрузить назначение модели.</p>}
        {connections.error && <p role="alert">Не удалось загрузить подключения моделей.</p>}
        {routing.data && <p>{model ? `Модель: ${model.model} · роль «${role}» · ${connectionName(model.connection_id)}` : 'Назначьте модель для планирования или написания в настройках ИИ.'}</p>}
        {routing.data && <p>{reviewer ? `Проверяющая модель: ${reviewer.model} · ${connectionName(reviewer.connection_id)}` : 'Назначьте модель проверки стиля в настройках ИИ.'}</p>}
        {tooLong && <p role="alert">Текст поля или контекст превышает 8000 символов. Сократите его перед запросом.</p>}
        <label>
          Уточнение для вариантов
          <textarea maxLength={2000} rows={2} value={instructions} onChange={(e) => setInstructions(e.target.value)} />
        </label>
        <label>
          Количество вариантов
          <select value={count} onChange={(e) => setCount(Number(e.target.value))}>
            {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </label>
        <button type="button" className="button" disabled={working || routing.isLoading || !!routing.error || connections.isLoading || !!connections.error || !model || !reviewer || tooLong || !connections.data?.items.some(c => c.id === model.connection_id && c.enabled) || !connections.data?.items.some(c => c.id === reviewer.connection_id && c.enabled)} onClick={() => void generate()}>
          {working ? 'Готовим и проверяем варианты…' : 'Сгенерировать'}
        </button>
        {error && <p role="alert">{error}</p>}
        {details.error && <p role="alert">Не удалось получить состояние задачи. Запросы могли быть платными. <button type="button" onClick={() => void details.refetch()}>Проверить состояние</button></p>}
        {details.data && ['failed', 'unknown_remote_outcome'].includes(details.data.status) && <p role="alert">{details.data.error || 'Проверка не завершена.'} Варианты не показаны.</p>}
        {stale && <p role="status">Исходный текст или контекст изменился. Сгенерируйте варианты заново.</p>}
        {result && <div aria-live="polite">
          {!!result.variants?.length && <p role="status">Проверка завершена. Выберите вариант ниже.</p>}
          {!result.variants?.length && <p>Проверяющая модель не подтвердила ни одного варианта.</p>}
          {result.verdicts?.filter((v) => v.status !== 'PASS').map((v) => <p key={v.index}>Вариант {v.index} не подтверждён: {v.reason}</p>)}
          <ol>{result.variants?.map((variant, i) => <li key={i}>
            <p style={{ whiteSpace: 'pre-wrap' }}>{variant}</p>
            <button type="button" className="button" disabled={stale || busy || (maxLength !== undefined && variant.length > maxLength)}
              onClick={() => void selectVariant(variant)}>
              Выбрать вариант {approvedIndices[i] ?? i + 1}
            </button>
            {maxLength !== undefined && variant.length > maxLength && <p>Вариант превышает допустимую длину поля.</p>}
          </li>)}</ol>
          <p>Выбор заполнит поле. Чтобы сохранить изменения, завершите форму.</p>
          <p className="muted">Создание: {result.model} · {result.provider}. Проверка: {result.review_model} · {result.review_provider}{result.transport === 'test' ? ' · тестовый транспорт' : ''}</p>
        </div>}
      </div>}
    </div>
  );
}
