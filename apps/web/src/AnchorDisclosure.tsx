import { useEffect, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, ApiError, json } from './api';
import { AnchorContinuation } from './AnchorContinuation';
import { AnchorCertificate, type Certificate } from './AnchorCertificate';

type Field = 'subject' | 'value' | 'holder';
type Anchor = { anchor_id: string; anchor_version: number; fingerprint: string; quote: string;
  redacted_fields: Field[]; transmitted_fields: Partial<Record<Field | 'predicate', string>> };
type Model = { connection_id: string; connection_name: string; provider: string; model: string; family: string };
type Preview = { revision_id: string; canon_head_id: string; anchors: Anchor[];
  models: Model[]; model_problem: string | null; tasks: Task[] };
type Result = { provider?: string; model?: string; actual_model?: string; transport?: string;
  response_id?: string | null; provider_request_id?: string | null; identifier_source?: string | null;
  output?: { status?: string; reason?: string; field_assessments?: { field: string; status: string; reason: string; quote?: string; citation_ids?: string[] }[] } };
type Task = { id: string; anchor_id: string; revision_id: string; status: string; phase: string;
  operator: 'owner' | 'delegated_codex'; approval: string; error: string | null;
  proof_current?: boolean;
  continuation_allowed?: boolean;
  snapshot_hash?: string; source_canon_head_id?: string | null;
  local_certificate_allowed?: boolean; local_certificate?: Certificate | null;
  anchor_version?: number; fingerprint?: string; fields?: string[]; reason?: string; supporting_quotes?: string[];
  first_result: Result | null; second_result: Result | null };
type Stored = { key: string; hash: string; taskId?: string; priorHashes?: string[] };
const labels: Record<string, string> = { subject: 'Участник', value: 'Значение', holder: 'Носитель знания', predicate: 'Тип факта' };
const statuses: Record<string, string> = { queued: 'Ожидает запуска', running: 'Выполняется', succeeded: 'Две проверки завершены', paused_stale: 'Исходные данные изменились', paused_review: 'Нужен разбор', paused_provider: 'Проблема модели или подключения', unknown_remote_outcome: 'Результат обращения к модели неизвестен' };
const isDeepSeekFlash = (model: Model | undefined) => model?.provider === 'deepseek' &&
  model.model.trim().toLowerCase().replace(/^models\//, '') === 'deepseek-flash';

async function hashBody(body: string) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(body));
  return Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('');
}
function storageKey(project: string, scene: string, anchor: string) {
  return `bookfactory:anchor-disclosure:${project}:${scene}:${anchor}`;
}
function readStored(key: string): Stored | null {
  try { const raw = localStorage.getItem(key); if (raw === null) return null;
    const value: unknown = JSON.parse(raw);
    if (value && typeof value === 'object' && 'key' in value && 'hash' in value &&
      typeof value.key === 'string' && typeof value.hash === 'string') return value as Stored;
  } catch { /* A damaged entry must never silently create a second request. */ }
  return { key: '', hash: 'unreadable' };
}

export function AnchorDisclosure({ project, scene }: { project: string; scene: string }) {
  const path = `/projects/${encodeURIComponent(project)}/scenes/${encodeURIComponent(scene)}/anchor-disclosures`;
  const [open, setOpen] = useState(false);
  const [selectedAnchor, setSelectedAnchor] = useState('');
  const preview = useQuery({ queryKey: ['anchor-disclosure-preview', project, scene], queryFn: () => api<Preview>(path),
    enabled: open, retry: false, refetchOnWindowFocus: false,
    refetchInterval: q => q.state.data?.tasks?.some(t => ['queued', 'running'].includes(t.status)) ? 5000
      : q.state.data?.tasks?.some(t => !!t.local_certificate) ? 15000 : false });
  return <details className="quality-report" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>Сверить скрытые поля фактов сцены</summary>
    {open && <>
      <p>Передача относится только к выбранному факту этой сцены. Двум моделям будут отправлены весь текст текущей сцены, данные выбранного факта и указанные цитаты. Запросы могут быть платными.</p>
      <p>Это решение о передаче данных на сверку. Оно не подтверждает факт, не изменяет канон и не означает готовность книги к публикации.</p>
      <p>До отправки сервис оценивает размер запроса. Для OpenAI эта предварительная оценка может быть излишне строгой.</p>
      {preview.isLoading && <p role="status">Загрузка данных сцены…</p>}
      {preview.error && <p role="alert">Не удалось загрузить данные: {preview.error.message}</p>}
      {preview.data && <>
        {preview.data.model_problem && <p role="alert">{preview.data.model_problem}</p>}
        {!preview.data.anchors.length && <p>Для текущей принятой версии сцены скрытых полей нет.</p>}
        {!!preview.data.anchors.length && <label>Выберите факт текущей сцены<select value={selectedAnchor} onChange={e => setSelectedAnchor(e.target.value)}>
          <option value="">Выберите факт</option>{preview.data.anchors.map((anchor, index) => <option key={anchor.anchor_id} value={anchor.anchor_id}>Факт {index + 1}</option>)}
        </select></label>}
        {preview.data.anchors.filter(anchor => anchor.anchor_id === selectedAnchor).map(anchor =>
          <DisclosureEditor key={anchor.anchor_id} project={project} scene={scene} path={path} source={preview.data!} anchor={anchor} />)}
        {!!preview.data.tasks?.length && <section><h4>История сверок этой сцены</h4>
          {preview.data.tasks.map(item => <details key={item.id}><summary>
            {item.revision_id === preview.data!.revision_id ? 'Текущая версия' : 'Прошлая версия'} · {statuses[item.status] || 'Состояние уточняется'}
          </summary><TaskResult task={item} project={project} scene={scene} /></details>)}
        </section>}
      </>}
    </>}
  </details>;
}

function DisclosureEditor({ project, scene, path, source, anchor }: { project: string; scene: string; path: string; source: Preview; anchor: Anchor }) {
  const queryClient = useQueryClient();
  const storage = storageKey(project, scene, anchor.anchor_id);
  const [stored, setStored] = useState<Stored | null>(() => readStored(storage));
  const [operator, setOperator] = useState<'' | 'owner' | 'delegated_codex'>('');
  const [first, setFirst] = useState('');
  const [second, setSecond] = useState('');
  const [firstLimit, setFirstLimit] = useState<number | null>(null);
  const [secondLimit, setSecondLimit] = useState<number | null>(null);
  const [selected, setSelected] = useState<Field[]>([]);
  const [quotes, setQuotes] = useState('');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false);
  const [error, setError] = useState('');
  const task = useQuery({ queryKey: ['anchor-disclosure-task', path, stored?.taskId],
    queryFn: () => api<Task>(`${path}/${encodeURIComponent(stored!.taskId!)}`), enabled: !!stored?.taskId,
    retry: false, refetchInterval: q => ['queued', 'running'].includes(q.state.data?.status || '') ? 3000 : false });
  useEffect(() => {
    if (task.data && !['queued', 'running'].includes(task.data.status))
      void queryClient.invalidateQueries({queryKey: ['anchor-disclosure-preview', project, scene]});
  }, [task.data?.id, task.data?.status, queryClient, project, scene]);
  const allSelected = anchor.redacted_fields.length > 0 && anchor.redacted_fields.every(f => selected.includes(f));
  const unsupported = anchor.redacted_fields.some(f => !['subject', 'value', 'holder'].includes(f));
  const firstModel = source.models.find(m => JSON.stringify([m.connection_id, m.model, m.family]) === first);
  const secondModel = source.models.find(m => JSON.stringify([m.connection_id, m.model, m.family]) === second);
  const validModels = !!firstModel && !!secondModel && firstModel.provider !== secondModel.provider;
  const activeElsewhere = source.tasks?.some(t => t.anchor_id === anchor.anchor_id &&
    ['queued', 'running', 'unknown_remote_outcome'].includes(t.status));
  const submitted = !!stored?.taskId;
  const recovering = !!stored?.key && !!stored.hash && stored.hash !== 'unreadable' && !submitted;
  async function submit() {
    if (submitting.current || busy || submitted || (activeElsewhere && !recovering) || !operator || !allSelected || unsupported || !validModels || !reason.trim() || !quotes.trim() || source.model_problem) return;
    submitting.current = true; setBusy(true); setError('');
    let used = stored;
    try {
      const body = JSON.stringify({ operator, expected_revision_id: source.revision_id, expected_canon_head_id: source.canon_head_id,
        anchor_id: anchor.anchor_id, expected_anchor_version: anchor.anchor_version, expected_fingerprint: anchor.fingerprint,
        fields: [...selected].sort(), supporting_quotes: quotes.split('\n').map(s => s.trim()).filter(Boolean), reason: reason.trim(),
        reviewers: [{model: firstModel!, limit: firstLimit}, {model: secondModel!, limit: secondLimit}].map(({model, limit}) =>
          ({connection_id: model.connection_id, model: model.model, family: model.family, ...(limit ? {output_limit: limit} : {})})) });
      const hash = await hashBody(body);
      let existing = used;
      const prior = Array.isArray(existing?.priorHashes) ? existing.priorHashes.filter(value => typeof value === 'string') : [];
      if (existing && existing.hash !== hash && existing.hash !== 'preflight-rejected' && !prior.includes(hash))
        throw new Error('Предыдущий запрос мог быть отправлен. Верните прежние данные и повторите с тем же ключом.');
      if (!existing) { existing = { key: crypto.randomUUID(), hash }; localStorage.setItem(storage, JSON.stringify(existing)); setStored(existing); }
      else if (existing.hash !== hash) {
        const priorHashes = [...new Set([...prior, existing.hash].filter(value => value && value !== 'preflight-rejected'))];
        existing = {...existing, hash, priorHashes}; localStorage.setItem(storage, JSON.stringify(existing)); setStored(existing);
      }
      used = existing;
      const result = await api<Task>(path, { ...json(JSON.parse(body)), headers: { 'Idempotency-Key': existing.key } });
      const next = { ...existing, taskId: result.id }; localStorage.setItem(storage, JSON.stringify(next)); setStored(next);
      void queryClient.invalidateQueries({queryKey: ['anchor-disclosure-preview', project, scene]});
    } catch (e) {
      const detail = e instanceof ApiError ? (e.details as {detail?: {code?: unknown}} | undefined)?.detail : undefined;
      const editable = e instanceof ApiError && (e.status === 422 ||
        (e.status === 409 && detail?.code === 'disclosure_preflight_not_started'));
      if (editable && used?.key) {
        // Keep the key: a concurrent duplicate can only resolve to the same
        // server-side task or a key/body conflict, never a second paid task.
        const prior = Array.isArray(used.priorHashes) ? used.priorHashes.filter(value => typeof value === 'string') : [];
        const priorHashes = [...new Set([...prior, used.hash].filter(value => value && value !== 'preflight-rejected'))];
        const rejected = {...used, hash:'preflight-rejected', priorHashes};
        localStorage.setItem(storage, JSON.stringify(rejected)); setStored(rejected);
      }
      setError(e instanceof Error ? e.message : 'Не удалось запустить сверку');
    } finally { submitting.current = false; setBusy(false); }
  }
  return <section className="panel" aria-label="Сверка факта сцены">
    <h4>Факт сцены · версия привязки {anchor.anchor_version}</h4>
    <p>Цитата привязки: <q>{anchor.quote}</q></p>
    <p>Версия сцены: <code>{source.revision_id}</code> · версия канона: <code>{source.canon_head_id}</code></p>
    <p>Отпечаток привязки: <code>{anchor.fingerprint}</code></p>
    <p>Данные выбранного факта, которые передаются на сверку:</p>
    <ul>{Object.entries(anchor.transmitted_fields).map(([field, value]) => <li key={field}>{labels[field] || field}: {value}</li>)}</ul>
    {unsupported && <p role="alert">Тип факта нельзя передать через эту сверку. Требуется отдельный разбор.</p>}
    {!submitted && activeElsewhere && <p role="alert">Сверка этого факта уже выполняется или её исход неизвестен. Откройте её в истории.</p>}
    {!submitted && <>
      <fieldset disabled={busy}><legend>Подтвердите каждое скрытое поле</legend>
        {anchor.redacted_fields.map(field => <label key={field}><input type="checkbox" checked={selected.includes(field)}
          onChange={e => setSelected(e.target.checked ? [...selected, field] : selected.filter(f => f !== field))} /> {labels[field]}</label>)}
      </fieldset>
      <label>Кто принимает решение<select value={operator} onChange={e => setOperator(e.target.value as typeof operator)}>
        <option value="">Выберите явно</option><option value="owner">Владелец лично</option>
        <option value="delegated_codex">Codex по поручению владельца</option></select></label>
      <p>Указанный оператор записывается как заявленный; автоматическая проверка личности не выполняется.</p>
      <p>Выберите две модели разных провайдеров для этой сверки. Назначения книги не изменятся.</p>
      {[{title: 'Первая модель', value: first, set: setFirst, model: firstModel, limit: firstLimit, setLimit: setFirstLimit},
        {title: 'Вторая модель', value: second, set: setSecond, model: secondModel, limit: secondLimit, setLimit: setSecondLimit}].map(choice =>
        <div key={choice.title}>
          <label>{choice.title}<select value={choice.value} onChange={e => {
            const value = e.target.value;
            choice.set(value);
            const selectedModel = source.models.find(m => JSON.stringify([m.connection_id, m.model, m.family]) === value);
            choice.setLimit(isDeepSeekFlash(selectedModel) ? 16000 : null);
          }}>
            <option value="">Выберите модель</option>{source.models.map(m => <option
              key={JSON.stringify([m.connection_id, m.model, m.family])} value={JSON.stringify([m.connection_id, m.model, m.family])}>
              {m.connection_name} · {m.provider} · {m.model}
            </option>)}
          </select></label>
          {choice.model && <label>Лимит ответа — {choice.title.toLowerCase()}<select
            value={choice.limit ?? ''} onChange={e => choice.setLimit(e.target.value ? Number(e.target.value) : null)}>
            <option value="16000">До 16 000 токенов</option>
            <option value="128000">До 128 000 токенов</option>
            <option value="">Стандартный предел — до 3 000 токенов</option>
          </select></label>}
        </div>)}
      {(firstLimit === 128000 || secondLimit === 128000) && <p>Доступность выбранного предела зависит от модели; запрос может быть дороже.</p>}
      {(isDeepSeekFlash(firstModel) || isDeepSeekFlash(secondModel)) && <p>
        DeepSeek Flash использует часть лимита на рассуждения. Увеличение предела до 16 000 может повысить стоимость: провайдер тарифицирует использованные входные и выходные токены, включая рассуждения. Сервис проверит выбранный предел по доступным данным модели до запуска; завершение ответа не гарантировано. Для повтора ранее отправленного запроса сохраните его прежний предел.
      </p>}
      {!!firstModel && !!secondModel && firstModel.provider === secondModel.provider && <p role="alert">Для независимой сверки нужны разные провайдеры.</p>}
      <label>Дословные цитаты текущей сцены, по одной в строке<textarea value={quotes} onChange={e => setQuotes(e.target.value)} /></label>
      <label>Основание передачи<textarea value={reason} onChange={e => setReason(e.target.value)} maxLength={2000} /></label>
      <button type="button" className="button" disabled={busy || (!!activeElsewhere && !recovering) || !operator || !allSelected || unsupported || !validModels || !quotes.trim() || !reason.trim() || !!source.model_problem}
        onClick={() => void submit()}>{busy ? 'Отправляем…' : activeElsewhere && recovering ? 'Найти отправленную сверку' : 'Отправить выбранный факт на сверку'}</button>
    </>}
    {error && <p role="alert">{error}</p>}
    {task.error && <p role="alert">Не удалось обновить результат: {task.error.message}</p>}
    {submitted && !task.data && !task.error && <p role="status">Загружаем результат сверки…</p>}
    {task.data && <TaskResult task={task.data} project={project} scene={scene} />}
    {task.data && ['succeeded', 'paused_stale', 'paused_review', 'paused_provider'].includes(task.data.status) &&
      <button type="button" className="button" onClick={() => {
        localStorage.removeItem(storage); setStored(null); setOperator(''); setSelected([]); setFirst(''); setSecond('');
        setFirstLimit(null); setSecondLimit(null);
        setQuotes(''); setReason(''); setError('');
      }}>Подготовить новую сверку</button>}
  </section>;
}

function TaskResult({task, project, scene}: {task: Task; project: string; scene: string}) {
  return <>
      <p role="status">{statuses[task.status] || 'Состояние уточняется'}{task.error ? `: ${task.error}` : ''}</p>
      {task.status === 'succeeded' && task.proof_current === true && <p>Подтверждение используется для текущего снимка сцены.</p>}
      {task.status === 'succeeded' && task.proof_current === false && <p>Подтверждение устарело или заменено и сейчас не используется.</p>}
      {task.status === 'succeeded' && task.proof_current === undefined && <p>Актуальность подтверждения не определена.</p>}
      <p>Версия сцены: <code>{task.revision_id}</code>. Оператор: {task.operator === 'owner' ? 'владелец' : 'Codex по поручению владельца'}; личность не проверялась.</p>
      {task.anchor_version != null && <p>Версия привязки: {task.anchor_version} · отпечаток: <code>{task.fingerprint}</code></p>}
      {task.fields?.length ? <p>Выбранные поля: {task.fields.map(field => labels[field] || field).join(', ')}.</p> : null}
      {task.reason && <p>Основание передачи: {task.reason}</p>}
      {task.supporting_quotes?.map(quote => <p key={quote}>Цитата для сверки: <q>{quote}</q></p>)}
      {[task.first_result, task.second_result].map((result, index) => result && <div key={index}>
        <strong>Проверяющий {index + 1}: {result.provider} · {result.actual_model || result.model}</strong>
        {result.response_id && <p>ID ответа: <code>{result.response_id}</code></p>}
        {result.provider_request_id && result.identifier_source === 'response_header' &&
          <p>ID запроса провайдера (заголовок ответа): <code>{result.provider_request_id}</code></p>}
        <p>{result.output?.status === 'PASS' ? 'Подтверждено' : result.output?.status === 'FAIL' ? 'Есть возражение' : 'Нет заключения'}: {result.output?.reason}</p>
        {result.output?.field_assessments?.map(item => <p key={item.field}>{labels[item.field] || item.field} — {item.status === 'PASS' ? 'подтверждено' : item.status === 'FAIL' ? 'есть возражение' : 'не определено'}: {item.reason}
          {item.quote && <> <q>{item.quote}</q></>}
          {item.citation_ids?.map((id, index) => {
            if (!/^Q[1-9][0-9]*$/.test(id)) return null;
            const number = Number(id.slice(1));
            const quote = Number.isSafeInteger(number) ? task.supporting_quotes?.[number - 1] : undefined;
            return quote ? <span key={index}> <q>{quote}</q></span> : null;
          })}
        </p>)}
      </div>)}
      {task.status === 'unknown_remote_outcome' && <p>Не запускайте эту сверку повторно до выяснения результата обращения.</p>}
      <AnchorContinuation key={task.id} project={project} scene={scene} sourceId={task.id} allowed={task.continuation_allowed === true} />
      <AnchorCertificate key={'certificate-' + task.id} project={project} scene={scene} taskId={task.id}
        allowed={task.local_certificate_allowed === true} snapshotHash={task.snapshot_hash}
        sourceCanonHead={task.source_canon_head_id} certificate={task.local_certificate} />
    </>;
}
