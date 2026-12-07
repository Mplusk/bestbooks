import {useEffect, useRef, useState} from 'react';
import {api, ApiError} from './api';

type Availability = {available: boolean; stage_index: number; reason: string; reason_code: string};
const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);

/** A preview only; the server rechecks the full evidence and route on POST. */
export function InplaceContinuation({runId, kind = 'write', onQueued}: {
  runId: string; kind?: 'write' | 'review'; onQueued: () => void;
}) {
  const [opened, setOpened] = useState(false);
  const [availability, setAvailability] = useState<Availability | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const [storageError, setStorageError] = useState(false);
  const key = useRef<string | null>(null);
  const pendingStage = useRef<number | null>(null);
  const alive = useRef(true);
  const generation = useRef(0);
  const busyRef = useRef(false);
  const storageKey = 'bookfactory.inplace-resume.v1:' + runId;

  useEffect(() => {
    alive.current = true;
    generation.current++;
    key.current = null;
    pendingStage.current = null;
    busyRef.current = false;
    setAvailability(null); setError(''); setBusy(false); setUncertain(false); setStorageError(false);
    try {
      const saved = sessionStorage.getItem(storageKey);
      if (saved !== null) {
        const parsed: unknown = JSON.parse(saved);
        if (!object(parsed) || typeof parsed.key !== 'string' || !/^[0-9a-f-]{36}$/i.test(parsed.key)
          || !Number.isSafeInteger(parsed.stage) || (parsed.stage as number) < 1) throw new Error('invalid key');
        key.current = parsed.key;
        pendingStage.current = parsed.stage as number;
        setUncertain(true);
      }
    } catch { setStorageError(true); setError('Не удалось восстановить ключ отправки; продолжение заблокировано.'); }
    return () => { alive.current = false; generation.current++; };
  }, [storageKey]);

  useEffect(() => {
    if (!opened) return;
    let active = true;
    api<unknown>('/jobs/' + encodeURIComponent(runId) + '/resume-here').then(value => {
      if (!object(value) || typeof value.available !== 'boolean' || !Number.isSafeInteger(value.stage_index)
        || (value.stage_index as number) < 0 || typeof value.reason !== 'string'
        || !['disabled', 'not_paused', 'unsupported_stage', 'unverified', 'ready'].includes(String(value.reason_code))
        || value.available !== (value.reason_code === 'ready')) throw new Error('Некорректный ответ сервера');
      if (active) setAvailability(value as Availability);
    }).catch(() => { if (active) setError('Не удалось проверить возможность продолжения.'); });
    return () => { active = false; };
  }, [opened, runId]);

  async function submit() {
    if ((!uncertain && !availability?.available) || busyRef.current || storageError) return;
    const recovering = uncertain;
    const token = generation.current;
    busyRef.current = true;
    setBusy(true); setError('');
    try {
      if (!key.current) {
        const created = crypto.randomUUID();
        if (!availability) throw new Error('Этап продолжения не подтверждён.');
        try { sessionStorage.setItem(storageKey, JSON.stringify({key: created, stage: availability.stage_index})); }
        catch { setStorageError(true); throw new Error('Не удалось сохранить ключ отправки; продолжение заблокировано.'); }
        key.current = created;
        pendingStage.current = availability.stage_index;
      }
      const response = await api<unknown>('/jobs/' + encodeURIComponent(runId) + '/resume-here/' + pendingStage.current, {
        method: 'POST', headers: {'Idempotency-Key': key.current},
      });
      if (!object(response) || response.id !== runId || response.kind !== kind
        || !['queued', 'running', 'waiting_retry', 'succeeded', 'paused_user', 'paused_stale', 'paused_review',
          'paused_provider', 'failed', 'unknown_remote_outcome', 'cancelled'].includes(String(response.status)))
        throw new Error('Ответ о продолжении не подтверждён');
      if (!alive.current || token !== generation.current) return;
      sessionStorage.removeItem(storageKey); key.current = null; pendingStage.current = null;
      if (alive.current) { setUncertain(false); onQueued(); }
    } catch (e) {
      if (alive.current && token === generation.current) {
        if (!recovering && e instanceof ApiError && [400, 401, 403, 404, 409, 422].includes(e.status)) {
          try { sessionStorage.removeItem(storageKey); key.current = null; pendingStage.current = null; }
          catch { setStorageError(true); }
        }
        setUncertain(Boolean(key.current));
        setError(e instanceof Error ? e.message : 'Не удалось подтвердить продолжение.');
      }
    } finally { if (token === generation.current) { busyRef.current = false; if (alive.current) setBusy(false); } }
  }

  return <details onToggle={event => setOpened(event.currentTarget.open)}>
    <summary>Продолжение с сохранённого этапа</summary>
    <p>Завершённые этапы сохраняются. Сервер повторно проверит исходный текст, результаты и настройки моделей перед запуском.</p>
    {opened && !availability && !error && <p role="status">Проверяем возможность продолжения…</p>}
    {availability && <p>{availability.reason}</p>}
    {opened && (availability?.available || uncertain) && <button className="button" type="button" disabled={busy || storageError}
      onClick={() => void submit()}>{busy ? 'Отправляем…' : uncertain ? 'Проверить отправку с прежним ключом' : 'Продолжить с этого этапа'}</button>}
    {uncertain && <p>Ответ на предыдущую отправку не получен. Повтор с тем же ключом не создаёт второе продолжение.</p>}
    {error && <p role="alert">{error}</p>}
  </details>;
}
