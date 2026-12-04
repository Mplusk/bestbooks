import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';

type Entity = { id: string; name: string; kind: string };
type Proposal = { id: string; omission_hash: string; version: number; payload: { subject_entity_id: string; predicate: string; value: string; timing: { at: string; quote: string; justification: string; calendar_id: string; layer: string } } };
const predicates: Record<string, string> = { intention: 'Намерение', status: 'Состояние', health: 'Здоровье', location: 'Местоположение', owner: 'Владелец', holder: 'Носитель', lost: 'Утрата', holds_clue: 'Обладает уликой', knows: 'Знание', inferred: 'Вывод', revealed: 'Раскрытие', belief: 'Мнение', opened: 'Открыто', resolved: 'Решено', exception: 'Исключение', ability: 'Способность', decorative_detail: 'Деталь' };
function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  if (value && typeof value === 'object') return `{${Object.entries(value as Record<string, unknown>).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0).map(([k, v]) => `${JSON.stringify(k)}:${canonical(v)}`).join(',')}}`;
  return JSON.stringify(value);
}
async function digest(value: unknown) {
  const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(canonical(value)));
  return [...new Uint8Array(hash)].map(x => x.toString(16).padStart(2, '0')).join('');
}

function OmissionForm({ issue, projectId, sceneId, validationId, revisionId, snapshotHash, proposals, entities, disabled }: {
  issue: Record<string, unknown>; projectId: string; sceneId: string; validationId: string; revisionId: string;
  snapshotHash: string; proposals: Proposal[]; entities: Entity[]; disabled: boolean;
}) {
  const client = useQueryClient();
  const hash = useQuery({ queryKey: ['omission-hash', snapshotHash, issue], queryFn: () => digest(issue) });
  const previous = proposals.find(p => p.omission_hash === hash.data);
  const [entity, setEntity] = useState(''); const [predicate, setPredicate] = useState('');
  const [value, setValue] = useState(''); const [tick, setTick] = useState('');
  const [calendar, setCalendar] = useState('story'); const [layer, setLayer] = useState('reality');
  const [timeQuote, setTimeQuote] = useState(''); const [why, setWhy] = useState('');
  const [actorQuote, setActorQuote] = useState(''); const [actionQuote, setActionQuote] = useState('');
  const [objectId, setObjectId] = useState(''); const [objectQuote, setObjectQuote] = useState('');
  const [recipientId, setRecipientId] = useState(''); const [recipientQuote, setRecipientQuote] = useState('');
  const save = useMutation({ mutationFn: () => api(`/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/validations/${encodeURIComponent(validationId)}/omission-proposals`, json({
    expected_revision_id: revisionId, expected_snapshot_hash: snapshotHash, omission_hash: hash.data,
    expected_version: previous?.version ?? 0, subject_entity_id: entity, predicate, value,
    timing: { at: tick, calendar_id: calendar, layer, justification: why, quote: timeQuote },
    ...(predicate === 'intention' ? { intention: { actor_entity_id: entity, actor_quote: actorQuote, action_quote: actionQuote,
      object_entity_id: objectId, object_quote: objectQuote, recipient_entity_id: recipientId, recipient_quote: recipientQuote,
      modality: 'narrated_intention', visibility: 'actor_only' } } : {}),
  })), onSuccess: () => { void client.invalidateQueries({ queryKey: ['omission-proposals', projectId, sceneId, validationId] }); } });
  return <div className="finding">
    <p>{typeof issue.description === 'string' ? issue.description : 'Пропущенный факт'}</p>
    <blockquote>«{typeof issue.quote === 'string' ? issue.quote : ''}»</blockquote>
    {previous && <p>Сохранено предложение, версия {previous.version}: {previous.payload.predicate} · {previous.payload.value}. Для изменения заполните поля заново.</p>}
    <form onSubmit={e => { e.preventDefault(); save.mutate(); }}>
      <label>Сущность<select required value={entity} onChange={e => setEntity(e.target.value)}><option value="">Выберите сущность</option>{entities.map(x => <option key={x.id} value={x.id}>{x.name}</option>)}</select></label>
      <label>Тип факта<select required value={predicate} onChange={e => setPredicate(e.target.value)}><option value="">Выберите тип</option>{Object.entries(predicates).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
      <label>Значение<input required value={value} onChange={e => setValue(e.target.value)} /></label>
      {predicate === 'intention' && <fieldset><legend>Подтверждение намерения</legend>
        <p>Выберите действующего персонажа в поле «Сущность». Намерение не означает, что действие уже совершено или что адресат о нём знает.</p>
        <label>Цитата с действующим персонажем<input required value={actorQuote} onChange={e => setActorQuote(e.target.value)} /></label>
        <label>Цитата о решении<input required value={actionQuote} onChange={e => setActionQuote(e.target.value)} /></label>
        <label>Предмет<select required value={objectId} onChange={e => setObjectId(e.target.value)}><option value="">Выберите предмет</option>{entities.filter(x => x.kind === 'item').map(x => <option key={x.id} value={x.id}>{x.name}</option>)}</select></label>
        <label>Цитата с предметом<input required value={objectQuote} onChange={e => setObjectQuote(e.target.value)} /></label>
        <label>Адресат<select required value={recipientId} onChange={e => setRecipientId(e.target.value)}><option value="">Выберите персонажа</option>{entities.filter(x => x.kind === 'character').map(x => <option key={x.id} value={x.id}>{x.name}</option>)}</select></label>
        <label>Цитата с адресатом<input required value={recipientQuote} onChange={e => setRecipientQuote(e.target.value)} /></label>
      </fieldset>}
      <label>Время события<input required pattern="-?[0-9]+" value={tick} onChange={e => setTick(e.target.value)} /></label>
      <label>Календарь<input required value={calendar} onChange={e => setCalendar(e.target.value)} /></label>
      <label>Слой<select value={layer} onChange={e => setLayer(e.target.value)}><option value="reality">Реальность</option><option value="dream">Сон</option><option value="memory">Воспоминание</option><option value="plan">План</option></select></label>
      <label>Точная цитата, подтверждающая время<input required value={timeQuote} onChange={e => setTimeQuote(e.target.value)} /></label>
      <label>Основание времени<input required value={why} onChange={e => setWhy(e.target.value)} /></label>
      <button className="button" disabled={disabled || !hash.data || save.isPending}>Сохранить предложение</button>
      {hash.isError && <p role="alert">Не удалось проверить отпечаток цитаты.</p>}
      {save.error && <p role="alert">{save.error instanceof Error ? save.error.message : 'Не удалось сохранить предложение.'}</p>}
      {save.isSuccess && <p role="status">Предложение сохранено и ожидает проверки; канон не изменён.</p>}
    </form>
  </div>;
}

export function OmissionProposals({ projectId, sceneId, validationId, revisionId, snapshotHash, omissions, disabled, onReady, onIntentions }: {
  projectId: string; sceneId: string; validationId: string; revisionId: string; snapshotHash: string;
  omissions: Record<string, unknown>[]; disabled: boolean; onReady: (ready: boolean) => void; onIntentions?: (items: {id: string; value: string}[]) => void;
}) {
  const base = `/projects/${encodeURIComponent(projectId)}`;
  const proposals = useQuery({ queryKey: ['omission-proposals', projectId, sceneId, validationId],
    queryFn: () => api<{ items: Proposal[] }>(`${base}/scenes/${encodeURIComponent(sceneId)}/validations/${encodeURIComponent(validationId)}/omission-proposals`) });
  const entities = useQuery({ queryKey: ['omission-entities', projectId], queryFn: () => api<Entity[]>(`${base}/entities`) });
  const hashes = useQuery({ queryKey: ['omission-hashes', snapshotHash, omissions], queryFn: () => Promise.all(omissions.map(digest)) });
  const ready = !!proposals.data && !!hashes.data && hashes.data.every(h => proposals.data!.items.some(p => p.omission_hash === h));
  // The parent uses this only to enable the next request; the server rechecks every version.
  return <div>
    <p>Для каждого пропуска укажите факт и подтверждённое время. Сохранение не меняет канон.</p>
    {(proposals.isError || entities.isError || hashes.isError) && <p role="alert">Не удалось загрузить предложения или сущности.</p>}
    {proposals.data && entities.data && omissions.map((issue, i) => <OmissionForm key={i} issue={issue} projectId={projectId} sceneId={sceneId} validationId={validationId} revisionId={revisionId} snapshotHash={snapshotHash} proposals={proposals.data!.items} entities={entities.data!} disabled={disabled} />)}
    <Readiness ready={ready} onReady={onReady} />
    <Intentions proposals={proposals.data?.items} onIntentions={onIntentions} />
  </div>;
}

function Intentions({ proposals, onIntentions }: { proposals?: Proposal[]; onIntentions?: (items: {id: string; value: string}[]) => void }) {
  useEffect(() => { onIntentions?.((proposals ?? []).filter(p => p.payload.predicate === 'intention').map(p => ({id: p.id, value: p.payload.value}))); }, [proposals, onIntentions]);
  return null;
}

function Readiness({ ready, onReady }: { ready: boolean; onReady: (ready: boolean) => void }) {
  useEffect(() => { onReady(ready); }, [ready, onReady]);
  return null;
}
