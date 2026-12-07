import { useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';

type Actor = 'owner' | 'delegated_codex';
type Saved = { key: string; operator: Actor; outputLimit?: number; taskId?: string };
type Continued = { id: string; status: string; phase: string; error: string | null };
const status: Record<string, string> = {queued:'Ожидает запуска', running:'Выполняется', succeeded:'Проверка завершена',
  paused_stale:'Данные изменились', paused_review:'Нужен разбор', paused_provider:'Ответ модели не завершён',
  unknown_remote_outcome:'Исход обращения к модели неизвестен'};

function read(key: string): Saved | null {
  try { const raw = localStorage.getItem(key); if (raw === null) return null;
    const data: unknown = JSON.parse(raw);
    if (data && typeof data === 'object' && 'key' in data && typeof data.key === 'string' &&
      'operator' in data && (data.operator === 'owner' || data.operator === 'delegated_codex') &&
      (!('outputLimit' in data) || (typeof data.outputLimit === 'number' && Number.isInteger(data.outputLimit) && data.outputLimit >= 16 && data.outputLimit <= 128000))) return data as Saved;
  } catch { /* Corrupt or inaccessible storage must not create another request. */ }
  return {key: '', operator: 'owner'};
}

export function AnchorContinuation({ project, scene, sourceId, allowed }: {
  project: string; scene: string; sourceId: string; allowed: boolean;
}) {
  const queryClient = useQueryClient();
  const path = `/projects/${encodeURIComponent(project)}/scenes/${encodeURIComponent(scene)}/anchor-disclosures`;
  const storage = `bookfactory:anchor-continuation:${project}:${scene}:${sourceId}`;
  const [saved, setSaved] = useState<Saved | null>(() => read(storage));
  const [actor, setActor] = useState<'' | Actor>('');
  const [outputLimit, setOutputLimit] = useState('16000');
  const validLimit = Number.isInteger(Number(outputLimit)) && Number(outputLimit) >= 16 && Number(outputLimit) <= 128000;
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const [error, setError] = useState('');
  const child = useQuery({ queryKey: ['anchor-continuation', path, saved?.taskId],
    queryFn: () => api<Continued>(`${path}/${encodeURIComponent(saved!.taskId!)}`), enabled: !!saved?.taskId,
    retry: false, refetchInterval: q => ['queued', 'running'].includes(q.state.data?.status || '') ? 3000 : false });
  if (!allowed && !saved) return null;
  // A replay of the exact previously submitted key only retrieves the
  // server's original child. It must remain available when a lost response
  // means the server has already made continuation_allowed false.
  const recovering = !!saved?.key && !saved.taskId;
  async function submit() {
    if ((!allowed && !recovering) || !actor || !validLimit || busy || pending.current || saved?.taskId) return;
    pending.current = true; setBusy(true); setError('');
    try {
      let existing = saved;
      if (existing && (!existing.key || existing.operator !== actor))
        throw new Error('Возможен ранее отправленный запрос. Выберите того же оператора и повторите с прежним ключом.');
      if (!existing) { existing = {key: crypto.randomUUID(), operator: actor, outputLimit: Number(outputLimit)}; localStorage.setItem(storage, JSON.stringify(existing)); setSaved(existing); }
      const task = await api<Continued>(`${path}/${encodeURIComponent(sourceId)}/continue`, {
        ...json({operator: actor, output_limit: existing.outputLimit ?? 16000}), headers: {'Idempotency-Key': existing.key},
      });
      const next = {...existing, taskId: task.id}; localStorage.setItem(storage, JSON.stringify(next)); setSaved(next);
      void queryClient.invalidateQueries({queryKey: ['anchor-disclosure-preview', project, scene]});
    } catch (e) { setError(e instanceof Error ? e.message : 'Не удалось продолжить проверку'); }
    finally { pending.current = false; setBusy(false); }
  }
  return <section aria-label="Продолжение второй проверки">
    <p>Первый подтверждённый результат сохранится и не будет оплачен повторно. Вторая модель получит тот же текст и выбранные данные с указанным лимитом ответа; новый запрос может быть платным. Разрешено одно явное продолжение.</p>
    {!saved?.taskId && (allowed || recovering) && <>
      <label>Кто продолжает проверку<select value={actor} onChange={e => setActor(e.target.value as '' | Actor)}>
        <option value="">Выберите явно</option><option value="owner">Владелец лично</option>
        <option value="delegated_codex">Codex по поручению владельца</option>
      </select></label>
      <label>Лимит ответа второй модели, токенов<input type="number" min={16} max={128000} step={1} value={saved ? (saved.outputLimit ?? 16000) : outputLimit} disabled={!!saved} onChange={e => setOutputLimit(e.target.value)} /></label>
      <button type="button" className="button" disabled={!actor || !validLimit || busy} onClick={() => void submit()}>
        {busy ? 'Отправляем…' : !allowed && recovering ? 'Найти отправленное продолжение' : 'Продолжить только вторую проверку'}
      </button>
    </>}
    {error && <p role="alert">{error}</p>}
    {child.error && <p role="alert">Не удалось обновить продолжение: {child.error.message}</p>}
    {saved?.taskId && !child.data && !child.error && <p role="status">Загрузка продолжения…</p>}
    {child.data && <p role="status">Продолжение: {status[child.data.status] || 'Состояние уточняется'}{child.data.error ? `: ${child.data.error}` : ''}. Подробный результат — в истории сверок этой сцены.</p>}
    {child.data?.status === 'unknown_remote_outcome' && <p>Не повторяйте обращение до выяснения результата.</p>}
  </section>;
}
