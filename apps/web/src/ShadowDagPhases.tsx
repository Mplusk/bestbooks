import { useQuery } from '@tanstack/react-query';
import { api } from './api';

const phases=[['draft','Черновик'],['deterministic','Локальные проверки'],['facts','Извлечение фактов'],
  ['canon','Проверка канона'],['style','Литературная проверка'],['edit','Редактура и сравнение'],['final','Итоговая проверка']] as const;
const ids=new Set<string>(phases.map(([id])=>id));
const states:Record<string,string>={recorded:'Есть запись',unknown:'Состояние неизвестно',running:'Выполняется',waiting_retry:'Ожидает повтора',
  paused:'Приостановлен',queued:'В очереди',stopped:'Остановлен',unknown_outcome:'Исход неизвестен',waiting:'Ожидает'};
const object=(v:unknown):v is Record<string,unknown>=>!!v && typeof v==='object' && !Array.isArray(v);
const count=(v:unknown):v is number=>typeof v==='number' && Number.isSafeInteger(v) && v>=0;
const hash=(v:unknown):v is string=>typeof v==='string' && /^[a-f0-9]{64}$/.test(v);
type Node={id:string;phase:string|null;state:string;record_count:number;output_hash:string|null;iteration:number|null;iteration_origin:string};
type Graph={run_id:string;sequence_source:string;nodes:Node[]};
function parse(value:unknown,runId:string):Graph|null {
  if (!object(value) || value.contract_version!=='bookfactory-shadow-dag-v1' || value.run_id!==runId
    || !['recorded','current_code_default'].includes(String(value.sequence_source)) || value.scheduler!==false
    || value.reuse_allowed!==false || value.future_branches_known!==false || !hash(value.projection_hash)
    || !Array.isArray(value.phases) || value.phases.length!==phases.length
    || !value.phases.every((p:unknown,i:number)=>object(p) && p.id===phases[i][0])
    || !Array.isArray(value.nodes) || value.nodes.length>400 || !Array.isArray(value.edges) || value.edges.length>800) return null;
  const known=new Set<string>(); const nodes:Node[]=[];
  for (const n of value.nodes) {
    if (!object(n) || typeof n.id!=='string' || !n.id || known.has(n.id)
      || (n.phase!==null && (typeof n.phase!=='string' || !ids.has(n.phase))) || typeof n.state!=='string'
      || !count(n.record_count) || !(n.output_hash===null || hash(n.output_hash))
      || !(n.iteration===null || count(n.iteration)) || !['recorded_revision_ids','unknown'].includes(String(n.iteration_origin))
      || (n.iteration===null)!==(n.iteration_origin==='unknown') || n.manifest_complete!==false || n.reusable!==false
      || !hash(n.input_manifest_hash) || (n.state==='recorded' && n.record_count===0)
      || (n.output_hash!==null && n.record_count===0)) return null;
    known.add(n.id); nodes.push(n as Node);
  }
  const degree=new Map([...known].map(id=>[id,0])); const adjacent=new Map<string,string[]>(); const seen=new Set<string>();
  for (const e of value.edges) {
    if (!object(e) || typeof e.source!=='string' || typeof e.target!=='string' || !known.has(e.source) || !known.has(e.target)
      || e.source===e.target || !['recorded_sequence','recorded_after'].includes(String(e.kind))) return null;
    const key=JSON.stringify([e.source,e.target,e.kind]); if(seen.has(key)) return null; seen.add(key);
    degree.set(e.target,degree.get(e.target)!+1); adjacent.set(e.source,[...(adjacent.get(e.source)||[]),e.target]);
  }
  const ready=[...degree].filter(([,n])=>n===0).map(([id])=>id); let visited=0;
  while(ready.length){const id=ready.pop()!;visited++;for(const target of adjacent.get(id)||[]){const d=degree.get(target)!-1;degree.set(target,d);if(d===0)ready.push(target);}}
  if(visited!==nodes.length) return null;
  return {run_id:runId,sequence_source:value.sequence_source as string,nodes};
}

export function ShadowDagPhases({runId}:{runId:string}) {
  const q=useQuery({queryKey:['shadow-dag',runId],enabled:!!runId,retry:false,
    queryFn:()=>api<unknown>('/jobs/'+encodeURIComponent(runId)+'/shadow-dag')});
  const graph=parse(q.data,runId);
  return <section aria-label="Семь фаз конвейера">
    <h3>Семь фаз конвейера</h3>
    <p>Это наблюдение по сохранённой истории, не исполнитель конвейера. Граф не возобновляет задачи и не подтверждает актуальность или прохождение проверок.</p>
    {q.isLoading && <p role="status">Загружаем фазы…</p>}
    {q.isFetching && !q.isLoading && graph && !q.error && <p role="status">Обновляем снимок; пока показаны последние данные.</p>}
    {q.error ? <div role="alert"><p>Не удалось загрузить фазы. Состояние неизвестно.</p><button className="button" type="button" onClick={()=>void q.refetch()}>Повторить загрузку фаз</button></div>
      : !q.isLoading && !graph ? <p role="alert">Снимок фаз неполный или повреждён.</p> : graph && <>
        {graph.sequence_source==='current_code_default' && <p>Исторический порядок не сохранён; предполагаемые этапы текущего кода не показаны.</p>}
        <ol>{phases.map(([id,label])=>{
          const items=graph.nodes.filter(n=>n.phase===id);
          return <li key={id}><strong>{label}</strong>{!items.length ? <span> · Нет записи; состояние неизвестно</span> : <ul>{items.map(n=><li key={n.id}>
            {states[n.state]||'Состояние неизвестно'}{n.state==='recorded' && n.output_hash===null ? ' · ответ не сохранён' : ''}
            {n.iteration===null ? ' · итерация неизвестна' : ` · итерация ${n.iteration+1} по записанным ID`}
          </li>)}</ul>}</li>;
        })}</ol>
        {graph.nodes.some(n=>n.phase===null) && <p>Есть записи без распознанной фазы; их назначение неизвестно.</p>}
        <p>Другие возможные ветки и зависимости могут отсутствовать. Хеши не доказывают корректность или возможность повторного использования.</p>
      </>}
  </section>;
}
