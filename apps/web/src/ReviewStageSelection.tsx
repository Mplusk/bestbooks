import {useEffect, useRef, useState} from 'react';
import {Link} from 'react-router-dom';
import {api, ApiError} from './api';

type Option={stage_index:number;role:string;candidate:boolean;completed_result_recorded:boolean;reason:string;target_kind?:'write'|'review';branch_id?:string|null};
type Pending={stage:number;key:string;taskId:string|null;kind?:'write'|'review';branch?:string|null};
const object=(value:unknown):value is Record<string,unknown>=>!!value && typeof value==='object' && !Array.isArray(value);
const names=['Извлечение фактов','Проверка канона','Проверка стиля','Итоговая проверка сервера'];
const roles=['extractor','continuity_reviewer','style_reviewer','final_validate'];
function parse(value:unknown,runId:string):Option[] | null {
  if(!object(value) || value.run_id!==runId || value.executable_graph!==false || !Array.isArray(value.options)) return null;
  if(value.method==='review-resume-v2-options-v1'){
    if(![3,4,5].includes(value.options.length))return null;
    if(!value.options.every((item:unknown,i:number)=>object(item) && item.stage_index===i
       && item.role===['scene_local_preflight','extractor','continuity_reviewer','style_reviewer','final_validate'][i] && typeof item.candidate==='boolean'
       && typeof item.completed_result_recorded==='boolean' && typeof item.reason==='string'
       && (!item.candidate || item.completed_result_recorded)))return null;
    return value.options as Option[];
  }
  if(value.method==='lqe-resume-options-v1'){
    if(value.options.length!==1)return null;
    const item=value.options[0];
    if(!object(item) || item.stage_index!==5 || item.role!=='quality_verifier' || typeof item.candidate!=='boolean'
       || typeof item.completed_result_recorded!=='boolean' || typeof item.reason!=='string'
       || (item.candidate && !item.completed_result_recorded))return null;
    return value.options as Option[];
  }
  if(value.method==='writer-resume-options-v1'){
    if(value.options.length!==1)return null;
    const item=value.options[0];
    if(!object(item) || item.stage_index!==1 || item.role!=='scene_local_preflight' || item.target_kind!=='write'
       || !(item.branch_id===null || (typeof item.branch_id==='string' && /^[a-z0-9-]{1,128}$/i.test(item.branch_id)))
       || typeof item.candidate!=='boolean' || typeof item.completed_result_recorded!=='boolean'
       || typeof item.reason!=='string' || (item.candidate && !item.completed_result_recorded)) return null;
    return value.options as Option[];
  }
  if(value.method!=='review-resume-options-v1' || value.options.length!==4) return null;
  if(!value.options.every((item:unknown,i:number)=>object(item) && item.stage_index===i && item.role===roles[i]
    && typeof item.candidate==='boolean' && typeof item.completed_result_recorded==='boolean'
    && typeof item.reason==='string' && (!item.candidate || item.completed_result_recorded))) return null;
  return value.options as Option[];
}

/** Advisory selection; every actual continuation is rechecked by POST. */
export function ReviewStageSelection({runId}:{runId:string}) {
  const [opened,setOpened]=useState(false),[options,setOptions]=useState<Option[]|null>(null);
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[pending,setPending]=useState<Pending|null>(null);
  const [storageError,setStorageError]=useState(false);
  const [refreshVersion,setRefreshVersion]=useState(0);
  const alive=useRef(true), generation=useRef(0), pendingRef=useRef<Pending|null>(null), busyRef=useRef(false);
  const storageKey='bookfactory.review-stage-selection.v1:'+runId;
  useEffect(()=>{
    alive.current=true;generation.current++;pendingRef.current=null;busyRef.current=false;
    setPending(null);setOptions(null);setError('');setBusy(false);setStorageError(false);
    try {
      const raw=sessionStorage.getItem(storageKey);
      if(raw!==null){
        const saved:unknown=JSON.parse(raw);
        if(!object(saved) || !Number.isSafeInteger(saved.stage) || ![0,1,2,3,4,5].includes(saved.stage as number)
           || typeof saved.key!=='string' || !/^[0-9a-f-]{36}$/i.test(saved.key)
           || !(saved.kind===undefined || saved.kind==='write' || saved.kind==='review')
           || !(saved.branch===undefined || saved.branch===null || (typeof saved.branch==='string' && /^[a-z0-9-]{1,128}$/i.test(saved.branch)))
           || !(saved.taskId===null || (typeof saved.taskId==='string' && /^[a-z0-9-]{1,128}$/i.test(saved.taskId)))) throw new Error('invalid');
        pendingRef.current=saved as Pending;setPending(saved as Pending);
      }
    } catch {setStorageError(true);setError('Не удалось восстановить отправку; новый запуск заблокирован.');}
    return ()=>{alive.current=false;generation.current++;};
  },[storageKey]);
  useEffect(()=>{
    if(!opened)return;
    let active=true;
    api<unknown>('/jobs/'+encodeURIComponent(runId)+'/resume-options').then(value=>{
      const parsed=parse(value,runId);if(!parsed)throw new Error('Некорректный ответ');
      if(active)setOptions(parsed);
    }).catch(()=>{if(active)setError('Не удалось проверить этапы для продолжения.');});
    return ()=>{active=false;};
  },[opened,runId,refreshVersion]);
  function chooseAnotherStage(){
    if(busyRef.current || storageError || !pendingRef.current?.taskId) return;
    try {
      sessionStorage.removeItem(storageKey);
    } catch {
      setStorageError(true);
      setError('Не удалось сохранить выбор этапа.');
      return;
    }
    pendingRef.current=null;
    setPending(null);
    setOptions(null);
    setError('');
    setRefreshVersion(version=>version+1);
  }
  async function submit(stage:number){
    if(busyRef.current || storageError || (pendingRef.current && pendingRef.current.stage!==stage)
       || (!pendingRef.current && !options?.find(option=>option.stage_index===stage)?.candidate)) return;
    const recovering=!!pendingRef.current, token=generation.current;
    busyRef.current=true;setBusy(true);setError('');
    try {
      let request=pendingRef.current;
      if(!request){
        const selected=options?.find(option=>option.stage_index===stage);
        request={stage,key:crypto.randomUUID(),taskId:null,kind:selected?.target_kind || (stage===5?'write':'review'),
                 ...(selected?.target_kind==='write'?{branch:selected.branch_id}: {})};
        sessionStorage.setItem(storageKey,JSON.stringify(request));pendingRef.current=request;setPending(request);
      }
      const response=await api<unknown>('/jobs/'+encodeURIComponent(runId)+'/resume-from/'+request.stage,
        {method:'POST',headers:{'Idempotency-Key':request.key}});
      if(!object(response) || typeof response.id!=='string' || !/^[a-z0-9-]{1,128}$/i.test(response.id)
         || response.retry_of!==runId || response.kind!==(request.kind || (request.stage===5?'write':'review'))
         || (request.branch!==undefined && response.branch_id!==request.branch))
        throw new Error('Ответ запуска не подтверждён.');
      request={...request,taskId:response.id};
      sessionStorage.setItem(storageKey,JSON.stringify(request));
      if(alive.current && token===generation.current){pendingRef.current=request;setPending(request);}
    } catch(e){
      // A timeout/rate limit from an intermediary can arrive after the POST
      // reached the server. Keep the key until the same request is resolved.
      if(!recovering && e instanceof ApiError && [400,401,403,404,409,422].includes(e.status)){
        try {sessionStorage.removeItem(storageKey);if(alive.current && token===generation.current){pendingRef.current=null;setPending(null);}}
        catch {if(alive.current && token===generation.current)setStorageError(true);}
      }
      if(alive.current && token===generation.current)setError(e instanceof Error?e.message:'Не удалось подтвердить запуск.');
    } finally {if(token===generation.current){busyRef.current=false;if(alive.current)setBusy(false);}}
  }
  return <details onToggle={event=>setOpened(event.currentTarget.open)}><summary>Выбрать этап продолжения</summary>
    <p>Доступны отдельные этапы продолжения. Список предварительный: сервер повторно проверит исходные данные, ветку, модели и доказательства при запуске. Это не полный граф и не разрешение на публикацию.</p>
    {opened && !options && !error && <p role="status">Проверяем этапы…</p>}
    {opened && !options && pending?.taskId && <Link to={'/runs?run='+encodeURIComponent(pending.taskId)+'#task-details'}>Открыть созданную задачу</Link>}
    {opened && !options && pending && !pending.taskId && <button type="button" className="button" disabled={busy||storageError}
      onClick={()=>void submit(pending.stage)}>{busy?'Отправляем…':'Проверить отправку с прежним ключом'}</button>}
    {opened && options && pending && !options.some(option=>option.stage_index===pending.stage) &&
      (pending.taskId ? <Link to={'/runs?run='+encodeURIComponent(pending.taskId)+'#task-details'}>Открыть созданную задачу</Link>
        : <button type="button" className="button" disabled={busy||storageError} onClick={()=>void submit(pending.stage)}>
          {busy?'Отправляем…':'Проверить отправку с прежним ключом'}</button>)}
    {options && <ol>{options.map(option=><li key={option.stage_index}><strong>{option.role==='scene_local_preflight'?'Локальная проверка текста':option.role==='extractor'?'Извлечение фактов':option.role==='continuity_reviewer'?'Проверка канона':option.role==='style_reviewer'?'Проверка стиля':option.role==='final_validate'?'Итоговая проверка сервера':option.stage_index===5?'Независимая литературная проверка':names[option.stage_index]}</strong> · {option.completed_result_recorded?(option.stage_index===5?'Предыдущие этапы записаны':'Результат записан'):'Предыдущие результаты не найдены'}
      <p>{option.reason}</p>
      {pending?.taskId && pending.stage===option.stage_index ? <Link to={'/runs?run='+encodeURIComponent(pending.taskId)+'#task-details'}>Открыть созданную задачу</Link> :
        ((option.candidate && !pending) || (pending?.stage===option.stage_index && !pending.taskId)) &&
        <button type="button" className="button" disabled={busy||storageError} onClick={()=>void submit(option.stage_index)}>
          {busy?'Отправляем…':pending?'Проверить отправку с прежним ключом':'Начать с этого этапа'}
        </button>}
    </li>)}</ol>}
    {pending?.taskId && options?.some(option=>option.candidate && option.stage_index!==pending.stage) &&
      <button type="button" className="button" disabled={busy||storageError} onClick={chooseAnotherStage}>
        Выбрать другой этап
      </button>}
    {pending && !pending.taskId && <p>Исход отправки не подтверждён. Повтор использует прежний ключ; другие этапы временно заблокированы.</p>}
    {error && <p role="alert">{error}</p>}
  </details>;
}
