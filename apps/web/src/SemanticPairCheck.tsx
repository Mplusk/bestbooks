import { useEffect, useRef, useState } from 'react';
import { api, json, ApiError } from './api';

const object=(v:unknown):v is Record<string,unknown>=>!!v && typeof v==='object' && !Array.isArray(v);
const dimensions:Record<string,string>={meaning:'Смысл',plot_facts:'Сюжетные факты',author_style:'Авторский стиль',emotion:'Эмоции',characters:'Персонажи',causality:'Причинные связи',literary_devices:'Художественные приёмы',spelling:'Грамотность',contradictions:'Противоречия',audience:'Возраст читателя',author_intent:'Авторский замысел',significant_losses:'Значимые потери'};
type Dimension={dimension:string; stronger:string; quote_a:string; quote_b:string; before_quote:string; after_quote:string; explanation:string};
type Critic={provider:string; actual_model:string; dimensions:Dimension[]; doubts:string[]};
type Task={id:string;status:string;is_current:boolean;critics:Critic[];error:string|null};
function unique(text:string,quote:unknown):quote is string {
  return typeof quote==='string' && !!quote.trim() && text.indexOf(quote)>=0 && text.indexOf(quote,text.indexOf(quote)+1)<0;
}
export function orientQuotes(candidate:'A'|'B',quoteA:string,quoteB:string) {
  return candidate==='A' ? {before_quote:quoteB,after_quote:quoteA} : {before_quote:quoteA,after_quote:quoteB};
}
function parse(v:unknown,scene:string,beforeId:string,afterId:string,beforeText:string,afterText:string):Task|null {
  if (!object(v) || typeof v.id!=='string' || !v.id || v.scene_id!==scene || v.before_revision_id!==beforeId || v.after_revision_id!==afterId
    || !['queued','running','succeeded','failed','stale','unknown_remote_outcome'].includes(String(v.status))
    || typeof v.is_current!=='boolean' || v.can_reuse_checks!==false || v.portable!==false || !Array.isArray(v.attempts) || v.attempts.length>2
    || (v.candidate_label!=='A' && v.candidate_label!=='B') || !['random','legacy_fixed'].includes(String(v.orientation_source))) return null;
  if (v.orientation_source==='legacy_fixed' && v.candidate_label!=='B') return null;
  const critics:Critic[]=[];
  if (v.status==='succeeded' && v.is_current) {
    const result=v.result;
    if (!object(result) || result.method!=='semantic-pair-advisory-v1' || result.status!=='needs_review'
      || result.can_reuse_checks!==false || result.canonical!==false || !object(result.source)
      || result.source.before_revision_id!==beforeId || result.source.after_revision_id!==afterId
      || result.source.before_text!==beforeText || result.source.after_text!==afterText
      || !Array.isArray(result.evidence) || result.evidence.length!==2) return null;
    if (v.orientation_source==='random' && result.source.blind_label!==v.candidate_label) return null;
    if (v.orientation_source==='legacy_fixed' && Object.hasOwn(result.source,'blind_label')) return null;
    for (const item of result.evidence) {
      if (!object(item) || !object(item.record) || item.record.status!=='succeeded' || item.record.transport!=='provider'
        || !['openai','deepseek','gigachat','ollama'].includes(String(item.record.provider))
        || typeof item.record.actual_model!=='string' || !item.record.actual_model.trim() || !object(item.record.output)
        || !Array.isArray(item.record.output.dimensions) || item.record.output.dimensions.length!==Object.keys(dimensions).length) return null;
      const observed:Dimension[]=[]; const seen=new Set<string>();
      for (const d of item.record.output.dimensions) {
        if (!object(d) || typeof d.dimension!=='string' || !Object.hasOwn(dimensions,d.dimension) || seen.has(d.dimension)
          || !['A','B','equal','uncertain'].includes(String(d.stronger)) || typeof d.quote_a!=='string' || typeof d.quote_b!=='string'
          || typeof d.explanation!=='string' || !d.explanation.trim()) return null;
        const ordered=orientQuotes(v.candidate_label,d.quote_a,d.quote_b);
        if (!unique(beforeText,ordered.before_quote) || !unique(afterText,ordered.after_quote)) return null;
        seen.add(d.dimension); observed.push({...d,...ordered} as Dimension);
      }
      const comparison=item.comparison;
      const reasons=object(comparison) && comparison.status==='INCONCLUSIVE' ? comparison.reasons : null;
      const doubts=Array.isArray(reasons) ? reasons.filter((reason):reason is string=>typeof reason==='string' && reason.length<=300) : [];
      critics.push({provider:item.record.provider as string,actual_model:item.record.actual_model,dimensions:observed,doubts});
    }
    const names=critics.map(c=>c.actual_model.trim().toLowerCase().replace(/^models\//,''));
    if (names[0]===names[1]) return null;
  } else if (v.result!==null) return null;
  const error=typeof v.error==='string' && v.error.length<=160 ? v.error : null;
  return {id:v.id,status:v.status as string,is_current:v.is_current,critics,error};
}

export function SemanticPairCheck({projectId,sceneId,beforeId,afterId,beforeText,afterText,disabled}:{projectId:string;sceneId:string;beforeId:string;afterId:string;beforeText:string;afterText:string;disabled:boolean}) {
  const [task,setTask]=useState<Task|null>(null),[error,setError]=useState(''),[sending,setSending]=useState(false),[uncertain,setUncertain]=useState(false);
  const [storageBlocked,setStorageBlocked]=useState(false);
  const key=useRef<string|null>(null), savedTask=useRef<string|null>(null), generation=useRef(0);
  const path=`/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/semantic-pair`;
  const storageKey='bookfactory.semantic-pair.v1:'+JSON.stringify([projectId,sceneId,beforeId,afterId]);
  useEffect(()=>{
    generation.current++;setTask(null);setError('');setSending(false);setUncertain(false);setStorageBlocked(false);key.current=null;savedTask.current=null;
    try {
      const raw=window.sessionStorage.getItem(storageKey);
      if (raw!==null) {
        const saved:unknown=JSON.parse(raw);
        if (!object(saved) || typeof saved.key!=='string' || !/^[0-9a-f-]{36}$/i.test(saved.key)
          || !(saved.taskId===null || (typeof saved.taskId==='string' && /^[a-z0-9-]{1,128}$/i.test(saved.taskId)))) throw new Error('invalid storage');
        key.current=saved.key; savedTask.current=saved.taskId as string|null; setUncertain(true);
      }
    } catch {setStorageBlocked(true);setError('Не удалось восстановить ключ запуска. Новый вызов заблокирован до проверки состояния задачи.');}
  },[storageKey,beforeText,afterText]);
  useEffect(()=>()=>{generation.current++;},[]);
  async function submit() {
    const token=++generation.current;
    setSending(true);setError('');
    try {
      if (!key.current) {
        const generated=crypto.randomUUID();
        // Persist before any network call. Never overwrite an unknown delivery
        // with a fresh key if storage is unavailable or corrupt.
        try { window.sessionStorage.setItem(storageKey,JSON.stringify({key:generated,taskId:null})); }
        catch {setStorageBlocked(true);throw new Error('storage unavailable');}
        key.current=generated;
      }
      const submittedKey=key.current;
      const value=savedTask.current
        ? await api<unknown>(path+'/'+encodeURIComponent(savedTask.current))
        : await api<unknown>(path,{...json({before_revision_id:beforeId,after_revision_id:afterId}),headers:{'Idempotency-Key':submittedKey}});
      const parsed=parse(value,sceneId,beforeId,afterId,beforeText,afterText);
      if (!parsed) throw new Error('Ответ запуска не подтверждён.');
      window.sessionStorage.setItem(storageKey,JSON.stringify({key:submittedKey,taskId:parsed.id}));
      if(token===generation.current){savedTask.current=parsed.id;setTask(parsed);setUncertain(false);}
    } catch (e) { if(token===generation.current){setError(e instanceof ApiError && e.status===409 ? e.message : 'Не удалось подтвердить отправку. Проверить можно только с прежним ключом.');setUncertain(true);} }
    finally {if(token===generation.current)setSending(false);}
  }
  useEffect(()=>{
    if (!task || !task.is_current || !['queued','running'].includes(task.status) || disabled) return;
    const token=generation.current;
    const timer=window.setTimeout(async()=>{
      try {
        const value=await api<unknown>(path+'/'+encodeURIComponent(task.id));
        const parsed=parse(value,sceneId,beforeId,afterId,beforeText,afterText);
        if(!parsed) throw new Error('Некорректный ответ');
        if(token===generation.current){setTask(parsed);setError('');}
      } catch {if(token===generation.current){setTask(null);setError('Не удалось обновить состояние. Повторный запуск не выполнен.');setUncertain(true);}}
    },4000);
    return ()=>window.clearTimeout(timer);
  },[task,path,sceneId,beforeId,afterId,beforeText,afterText,disabled]);
  const status:Record<string,string>={queued:'В очереди',running:'Выполняется',succeeded:'Ответы сохранены',failed:'Проверка остановлена',stale:'Контекст изменился',unknown_remote_outcome:'Исход запроса неизвестен'};
  const unresolved=[...new Set(task?.critics.flatMap(c=>c.dimensions.filter(d=>d.stronger==='uncertain').map(d=>dimensions[d.dimension])) ?? [])];
  return <section aria-label="Сравнение двумя моделями">
    <h4>Независимая сверка двумя моделями</h4>
    <p>Потребуются два вызова настроенных моделей; Google API для этого запуска запрещён. Результат носит рекомендательный характер: смысл и допуск к публикации не гарантируются, прежние проверки не переносятся.</p>
    {!task && <button className="button" type="button" disabled={disabled||sending||storageBlocked} onClick={()=>void submit()}>{sending?'Отправляем…':uncertain?(savedTask.current?'Проверить состояние задачи':'Проверить отправку по прежнему ключу'):'Запустить сверку двух версий'}</button>}
    {error && <p role="alert">{error}</p>}
    {task && !disabled && <div role="status">
      {!task.is_current ? <p>Контекст или версия изменились. Старый результат скрыт; обновите редактор.</p> : <>
        <p>{status[task.status]}</p>
        {unresolved.length>0 && <p>Остались вопросы по критериям «{unresolved.join('», «')}».</p>}
        {task.status==='unknown_remote_outcome' && <p>Автоматический повтор отключён. Проверьте состояние у провайдера.</p>}
        {task.status==='failed' && <p>{task.error || 'Сверка остановлена. Автоматического повтора не будет.'}</p>}
        {task.critics.map(c=><details key={c.actual_model}><summary>{c.provider} · {c.actual_model}</summary>
          {c.doubts.length>0 && <ul>{c.doubts.map((reason,index)=><li key={index}>{reason}</li>)}</ul>}
          {c.dimensions.map(d=><div key={d.dimension}><strong>{dimensions[d.dimension]}</strong><p>{d.explanation}</p>
            {d.stronger==='uncertain' && <p>Модель не пришла к выводу.</p>}
            <p>Предыдущая версия: <q>{d.before_quote}</q></p><p>Текущая версия: <q>{d.after_quote}</q></p></div>)}
        </details>)}
      </>}
    </div>}
  </section>;
}
