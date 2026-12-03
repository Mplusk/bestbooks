import { useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api, json, type Routing } from './api';

type Props = {
  field: string;
  value: string;
  onSelect: (value: string) => void;
  context?: string;
  projectId?: string | null;
  bookId?: string | null;
  maxLength?: number;
};

type Result = { variants: string[]; model: string; provider: string; transport: string };

/** Suggestions stay in the form until the author separately saves it. */
export function TextSuggestions({ field, value, onSelect, context = '', projectId, bookId, maxLength }: Props) {
  const [open, setOpen] = useState(false);
  const [instructions, setInstructions] = useState('');
  const [count, setCount] = useState(3);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<Result | null>(null);
  const [source, setSource] = useState('');
  const pending = useRef(false);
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
  const model = routing.data?.bindings?.planner ?? routing.data?.bindings?.writer;
  const role = routing.data?.bindings?.planner ? 'планирование' : 'написание';
  const stale = result !== null && source !== signature;
  const tooLong = value.length > 8000 || context.length > 8000;

  async function generate() {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError('');
    setResult(null);
    const snapshot = signature;
    try {
      const answer = await api<Result>('/text-suggestions', json({
        project_id: projectId || null,
        book_id: bookId || null,
        field, current: value, context, instructions, count,
      }));
      if (!Array.isArray(answer.variants) || !answer.variants.every((v) => typeof v === 'string')) {
        throw new Error('Сервис вернул некорректные варианты.');
      }
      setSource(snapshot);
      setResult(answer);
    } catch (e) {
      setError((e instanceof Error ? e.message : 'Не удалось подготовить варианты.') + ' Если связь прервалась, результат запроса может быть неизвестен, а повторный запрос может быть платным.');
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
        <p>Текущий текст, контекст и указания будут отправлены выбранному провайдеру ИИ. Для проекта или книги также передаются их названия и описания. Запрос может быть платным.</p>
        {routing.isLoading && <p>Загружаем назначение модели…</p>}
        {routing.error && <p role="alert">Не удалось загрузить назначение модели.</p>}
        {routing.data && <p>{model ? `Модель: ${model.model} · роль «${role}»` : 'Назначьте модель для планирования или написания в настройках ИИ.'}</p>}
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
        <button type="button" className="button" disabled={busy || routing.isLoading || !!routing.error || !model || tooLong} onClick={() => void generate()}>
          {busy ? 'Готовим варианты…' : 'Сгенерировать'}
        </button>
        {error && <p role="alert">{error}</p>}
        {stale && <p role="status">Исходный текст или контекст изменился. Сгенерируйте варианты заново.</p>}
        {result && <div>
          <p>Модель {result.model} · {result.provider}{result.transport === 'test' ? ' · тестовый транспорт' : ''}</p>
          {!result.variants.length && <p>Варианты не получены.</p>}
          <ol>{result.variants.map((variant, i) => <li key={i}>
            <p style={{ whiteSpace: 'pre-wrap' }}>{variant}</p>
            <button type="button" className="button" disabled={stale || busy || (maxLength !== undefined && variant.length > maxLength)}
              onClick={() => { if (latest.current === source) onSelect(variant); }}>
              Выбрать вариант {i + 1}
            </button>
            {maxLength !== undefined && variant.length > maxLength && <p>Вариант превышает допустимую длину поля.</p>}
          </li>)}</ol>
          <p>Выбор заполнит поле. Чтобы сохранить изменения, завершите форму.</p>
        </div>}
      </div>}
    </div>
  );
}
