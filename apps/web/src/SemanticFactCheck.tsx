import {useEffect, useRef, useState} from 'react';
import {api, ApiError, json} from './api';

const object = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const unique = (text: string, value: unknown) => typeof value === 'string' && !!value.trim()
  && text.indexOf(value) >= 0 && text.indexOf(value, text.indexOf(value) + 1) < 0;
type Assessment = {agreement: string; first: Record<string, unknown>; second: Record<string, unknown>};
type Task = {id: string; status: string; current: boolean; models: string[]; assessments: Assessment[]};
type Props = {projectId: string; sceneId: string; beforeId: string; afterId: string; beforeReport: string;
  afterReport: string; beforeText: string; afterText: string; disabled: boolean};

function parse(value: unknown, props: Props): Task | null {
  if (!object(value) || typeof value.id !== 'string' || !value.id || value.scene_id !== props.sceneId
    || value.before_revision_id !== props.beforeId || value.after_revision_id !== props.afterId
    || !['queued','running','succeeded','failed','stale','unknown_remote_outcome'].includes(String(value.status))
    || typeof value.is_current !== 'boolean' || value.can_reuse_checks !== false || value.portable !== false) return null;
  const models: string[] = [], assessments: Assessment[] = [];
  if (value.status === 'succeeded' && value.is_current) {
    const result = value.result;
    if (!object(result) || result.method !== 'semantic-fact-advisory-v1' || result.status !== 'needs_review'
      || result.can_reuse_checks !== false || result.canonical !== false || !object(result.source)
      || result.source.before_revision_id !== props.beforeId || result.source.after_revision_id !== props.afterId
      || result.source.before_text !== props.beforeText || result.source.after_text !== props.afterText
      || !object(result.source.fact_review_source) || !object(result.assessment) || !Array.isArray(result.evidence)
      || result.evidence.length !== 2 || !Array.isArray(result.assessment.items)) return null;
    const source = result.source.fact_review_source;
    if (!['semantic-fact-assessments-v1','semantic-fact-no-difference-v1'].includes(String(source.method))
      || source.before_report_id !== props.beforeReport || source.after_report_id !== props.afterReport
      || source.before_text !== props.beforeText || source.after_text !== props.afterText
      || !Array.isArray(source.items) || !source.items.length || source.items.length > 100
      || result.assessment.method !== source.method || typeof result.assessment.source_hash !== 'string'
      || result.assessment.items.length !== source.items.length || result.assessment.can_reuse_checks !== false
      || result.assessment.canon_changed !== false) return null;
    const outputs: Record<string, unknown>[][] = [];
    for (const entry of result.evidence) {
      if (!object(entry) || !object(entry.record) || !object(entry.comparison) || entry.record.status !== 'succeeded'
        || entry.record.transport !== 'provider' || !['openai','ollama','deepseek','gigachat'].includes(String(entry.record.provider))
        || typeof entry.record.actual_model !== 'string' || !entry.record.actual_model.trim() || !object(entry.record.output)
        || entry.record.output.source_hash !== result.assessment.source_hash
        || entry.comparison.source_hash !== entry.record.output.source_hash
        || entry.comparison.reviewed_output_hash !== entry.record.output.reviewed_output_hash
        || !Array.isArray(entry.record.output.assessments) || entry.record.output.assessments.length !== source.items.length
        || !entry.record.output.assessments.every(object)) return null;
      models.push(String(entry.record.provider) + ' · ' + entry.record.actual_model);
      outputs.push(entry.record.output.assessments);
    }
    const identities = result.evidence.map(entry => (entry as {record:{actual_model:string}}).record.actual_model.trim().toLowerCase().replace(/^models\//,''));
    if (identities[0] === identities[1]) return null;
    const seen = new Set<string>();
    for (const row of result.assessment.items) {
      if (!object(row) || typeof row.item_hash !== 'string' || seen.has(row.item_hash)
        || !['supported_by_two_models','no_difference_supported_by_two_models','disagreement_or_inconclusive'].includes(String(row.agreement))
        || !object(row.first) || !object(row.second)) return null;
      const item = source.items.find(candidate => object(candidate) && candidate.item_hash === row.item_hash);
      if (!object(item)) return null;
      const oldQuote = source.method === 'semantic-fact-no-difference-v1' ? item.before_excerpt
        : object(item.before) ? item.before.quote : null;
      const newQuote = source.method === 'semantic-fact-no-difference-v1' ? item.after_excerpt
        : object(item.after) ? item.after.quote : null;
      if ((oldQuote !== null && !unique(props.beforeText,oldQuote)) || (newQuote !== null && !unique(props.afterText,newQuote))) return null;
      for (const [index,answer] of [row.first,row.second].entries()) {
        if (answer.item_hash !== row.item_hash || !['SUPPORTED','REJECTED','INCONCLUSIVE'].includes(String(answer.verdict))
          || answer.before_quote !== oldQuote || answer.after_quote !== newQuote
          || typeof answer.reason !== 'string' || !answer.reason.trim()) return null;
        const matching=outputs[index].filter(candidate=>candidate.item_hash===row.item_hash);
        if (matching.length!==1 || ['item_hash','verdict','before_quote','after_quote','reason']
          .some(field=>matching[0][field]!==answer[field])) return null;
      }
      const both=row.first.verdict==='SUPPORTED' && row.second.verdict==='SUPPORTED';
      if ((row.agreement==='disagreement_or_inconclusive')===both
        || (row.agreement==='no_difference_supported_by_two_models' && source.method!=='semantic-fact-no-difference-v1')
        || (row.agreement==='supported_by_two_models' && source.method!=='semantic-fact-assessments-v1')) return null;
      seen.add(row.item_hash); assessments.push({agreement:String(row.agreement),first:row.first,second:row.second});
    }
  } else if (value.result !== null) return null;
  return {id:value.id,status:String(value.status),current:value.is_current,models,assessments};
}

export function SemanticFactCheck(props: Props) {
  const {projectId,sceneId,beforeId,afterId,beforeReport,afterReport,beforeText,afterText,disabled}=props;
  const [opened,setOpened]=useState(false), [available,setAvailable]=useState<boolean|null>(null), [notice,setNotice]=useState(''),
    [task,setTask]=useState<Task|null>(null), [error,setError]=useState(''), [busy,setBusy]=useState(false),
    [uncertain,setUncertain]=useState(false), [storageBlocked,setStorageBlocked]=useState(false);
  const key=useRef<string|null>(null), taskId=useRef<string|null>(null), generation=useRef(0);
  const path=`/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}`;
  const storageKey='bookfactory.semantic-fact.v1:'+JSON.stringify([projectId,sceneId,beforeId,afterId,beforeReport,afterReport]);
  useEffect(()=>{
    generation.current++;setTask(null);setError('');setBusy(false);setUncertain(false);setStorageBlocked(false);setAvailable(null);setOpened(false);
    key.current=null;taskId.current=null;
    try {const raw=sessionStorage.getItem(storageKey); if(raw!==null){const saved:unknown=JSON.parse(raw);
      if(!object(saved) || typeof saved.key!=='string' || !/^[0-9a-f-]{36}$/i.test(saved.key)
        || !(saved.taskId===null || (typeof saved.taskId==='string' && /^[a-z0-9-]{1,128}$/i.test(saved.taskId)))) throw new Error('invalid');
      key.current=saved.key;taskId.current=saved.taskId as string|null;setUncertain(true);
    }} catch {setStorageBlocked(true);setError('Не удалось восстановить ключ запуска; новая отправка заблокирована.');}
    return ()=>{generation.current++;};
  },[storageKey,beforeText,afterText,disabled]);
  useEffect(()=>{if(!opened)return;let active=true;
    api<unknown>(path+'/semantic-fact-availability').then(value=>{
      if(!object(value)||typeof value.available!=='boolean'||typeof value.reason!=='string')throw new Error('invalid');
      if(active){setAvailable(value.available);setNotice(value.reason);}
    }).catch(()=>{if(active)setError('Не удалось проверить доступность.');});
    return ()=>{active=false;};
  },[opened,path]);
  async function submit(){const token=++generation.current;setBusy(true);setError('');
    try {
      if(!key.current){const created=crypto.randomUUID();try{sessionStorage.setItem(storageKey,JSON.stringify({key:created,taskId:null}));}
        catch{setStorageBlocked(true);throw new Error('Не удалось сохранить ключ запуска.');}key.current=created;}
      const value=taskId.current ? await api<unknown>(path+'/semantic-pair/'+encodeURIComponent(taskId.current))
        : await api<unknown>(path+'/semantic-pair',{...json({before_revision_id:beforeId,after_revision_id:afterId,
          before_report_id:beforeReport,after_report_id:afterReport}),headers:{'Idempotency-Key':key.current}});
      const parsed=parse(value,props);if(!parsed)throw new Error('Ответ проверки не подтверждён.');
      sessionStorage.setItem(storageKey,JSON.stringify({key:key.current,taskId:parsed.id}));
      if(token===generation.current){taskId.current=parsed.id;setTask(parsed);setUncertain(false);}
    }catch(e){if(token===generation.current){setError(e instanceof ApiError?e.message:'Не удалось подтвердить отправку.');setUncertain(Boolean(key.current));}}
    finally{if(token===generation.current)setBusy(false);}
  }
  useEffect(()=>{if(!task || !task.current || !['queued','running'].includes(task.status) || disabled)return;
    const token=generation.current;const timer=window.setTimeout(async()=>{
      try{const parsed=parse(await api<unknown>(path+'/semantic-pair/'+encodeURIComponent(task.id)),props);
        if(!parsed)throw new Error('invalid');if(token===generation.current){setTask(parsed);setError('');}}
      catch{if(token===generation.current){setTask(null);setError('Не удалось обновить состояние.');setUncertain(true);}}
    },4000);return ()=>window.clearTimeout(timer);
  },[task,path,disabled,sceneId,beforeId,afterId,beforeReport,afterReport,beforeText,afterText]);
  const status:Record<string,string>={queued:'В очереди',running:'Выполняется',succeeded:'Ответы сохранены',failed:'Проверка остановлена',stale:'Контекст изменился',unknown_remote_outcome:'Исход запроса неизвестен'};
  return <details onToggle={event=>setOpened(event.currentTarget.open)}><summary>Проверить смысл двумя моделями</summary>
    <p>Две независимые модели проверят фрагменты и причины. Согласие не переносит старые проверки и не меняет канон; Google API не используется.</p>
    {opened && available===null && !error && <p role="status">Проверяем доступность…</p>}
    {notice && <p>{notice}</p>}
    {!task && (available || uncertain) && <button className="button" type="button" disabled={disabled||busy||storageBlocked}
      onClick={()=>void submit()}>{busy?'Отправляем…':uncertain?'Проверить прежнюю отправку':'Запустить проверку'}</button>}
    {error && <p role="alert">{error}</p>}
    {task && !disabled && <div role="status">{!task.current ? <p>Версия или настройки изменились; старый результат скрыт.</p> : <>
      <p>{status[task.status]}</p>{task.status==='unknown_remote_outcome' && <p>Автоматический повтор отключён.</p>}
      {task.models.length===2 && <p>{task.models.join(' / ')}</p>}
      {task.assessments.map((item,index)=><div key={index}><strong>{item.agreement==='disagreement_or_inconclusive'?'Нужно разобраться':'Обе модели подтвердили оценку'}</strong>
        {[item.first,item.second].map((answer,i)=><div key={i}><p>{task.models[i]}: {String(answer.reason)}</p>
          {typeof answer.before_quote==='string' && <p>До: <q>{answer.before_quote}</q></p>}
          {typeof answer.after_quote==='string' && <p>После: <q>{answer.after_quote}</q></p>}</div>)}</div>)}
    </>}</div>}
  </details>;
}
