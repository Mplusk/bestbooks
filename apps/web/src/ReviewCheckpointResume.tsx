import {useEffect, useRef, useState} from 'react';
import {Link} from 'react-router-dom';
import {api, ApiError} from './api';

const object=(value:unknown):value is Record<string,unknown>=>!!value && typeof value==='object' && !Array.isArray(value);
type Availability={enabled:boolean; candidate:boolean; reason:string};
function parse(value:unknown,runId:string,stage:1|2):Availability|null {
  if (!object(value) || value.method!=='review-stage-checkpoint-v1' || value.run_id!==runId
    || typeof value.resume_enabled!=='boolean' || !Array.isArray(value.checkpoints)) return null;
  if(stage===2 && typeof value.style_resume_enabled!=='boolean') return null;
  const enabled=stage===1 ? value.resume_enabled : value.style_resume_enabled as boolean;
  if(stage===2 && enabled && !value.resume_enabled) return null;
  const found=value.checkpoints.filter(x=>object(x) && x.stage_index===stage && x.role===(stage===1?'continuity_reviewer':'style_reviewer'));
  if (found.length>1) return null;
  if (!found.length) return {enabled,candidate:false,reason:stage===1?'Сохранённая контрольная точка проверки связности не найдена.':'Сохранённая контрольная точка проверки стиля не найдена.'};
  const point=found[0];
  if (!object(point) || typeof point.resume_candidate!=='boolean' || typeof point.reuse_reason!=='string'
    || !(point.reusable===null || point.reusable===false) || typeof point.reuse_requires_preflight!=='boolean'
    || !['provider','test'].includes(String(point.transport))
    || (point.resume_candidate && (!enabled || point.reusable!==null || !point.reuse_requires_preflight))) return null;
  return {enabled,candidate:point.resume_candidate && point.transport==='provider',
    reason:point.transport==='test'?'Это тестовый ответ; продолжение на его основе недоступно.':point.reuse_reason};
}
export function ReviewCheckpointResume({runId,stage=1}:{runId:string;stage?:1|2}) {
  const [opened,setOpened]=useState(false),[availability,setAvailability]=useState<Availability|null>(null),[error,setError]=useState(''),
    [busy,setBusy]=useState(false),[taskId,setTaskId]=useState<string|null>(null),[uncertain,setUncertain]=useState(false),[storageError,setStorageError]=useState(false);
  const generation=useRef(0), key=useRef<string|null>(null);
  const storageKey='bookfactory.review-resume.v1:'+runId+(stage===2?':style':'');
  useEffect(()=>{
    generation.current++;setOpened(false);setAvailability(null);setError('');setBusy(false);setTaskId(null);setUncertain(false);setStorageError(false);key.current=null;
    try {
      const raw=sessionStorage.getItem(storageKey);
      if(raw!==null){
        const saved:unknown=JSON.parse(raw);
        if(!object(saved) || typeof saved.key!=='string' || !/^[0-9a-f-]{36}$/i.test(saved.key)
          || !(saved.taskId===null || (typeof saved.taskId==='string' && /^[a-z0-9-]{1,128}$/i.test(saved.taskId)))) throw new Error('invalid');
        key.current=saved.key;setTaskId(saved.taskId as string|null);setUncertain(saved.taskId===null);
      }
    } catch {setStorageError(true);setError('Не удалось восстановить ключ отправки; новый запуск заблокирован.');}
    return ()=>{generation.current++;};
  },[storageKey]);
  useEffect(()=>{
    if(!opened)return;
    const token=generation.current;
    api<unknown>('/jobs/'+encodeURIComponent(runId)+'/stage-checkpoints').then(value=>{
      const parsed=parse(value,runId,stage);if(!parsed)throw new Error('Данные контрольных точек неполные.');
      if(token===generation.current){setAvailability(parsed);}
    }).catch(()=>{if(token===generation.current)setError('Не удалось загрузить контрольные точки.');});
  },[opened,runId,stage]);
  async function submit(){
    const token=++generation.current;setBusy(true);setError('');
    try {
      if(!key.current){
        const created=crypto.randomUUID();
        try {sessionStorage.setItem(storageKey,JSON.stringify({key:created,taskId:null}));}
        catch {setStorageError(true);throw new Error('Не удалось сохранить ключ отправки; запуск заблокирован.');}
        key.current=created;
      }
      const response=await api<unknown>('/jobs/'+encodeURIComponent(runId)+'/resume-review-from/'+stage,{
        method:'POST',headers:{'Idempotency-Key':key.current}});
      if(!object(response) || typeof response.id!=='string' || !response.id || response.retry_of!==runId || response.kind!=='review')
        throw new Error('Ответ запуска не подтверждён.');
      sessionStorage.setItem(storageKey,JSON.stringify({key:key.current,taskId:response.id}));
      if(token===generation.current){setTaskId(response.id);setUncertain(false);}
    } catch(e){if(token===generation.current){setError(e instanceof Error?e.message:'Не удалось подтвердить запуск.');
      setUncertain(previous=>previous || !(e instanceof ApiError) || e.status>=500);}}
    finally{if(token===generation.current)setBusy(false);}
  }
  return <details onToggle={event=>setOpened(event.currentTarget.open)}><summary>{stage===1?'Контрольные точки проверки':'Контрольная точка стиля'}</summary>
    <p>{stage===1?'Можно запросить повторное использование проверки связности основной ветки.':'Можно запросить повторное использование проверок связности и стиля основной ветки.'} Остальные этапы выполнятся по обычным правилам; новые вызовы моделей могут быть платными. Google API запрещён.</p>
    {opened && !availability && !error && <p role="status">Проверяем доступность…</p>}
    {availability && <p>{availability.reason}</p>}
    {taskId ? <Link to={'/runs?run='+encodeURIComponent(taskId)+'#task-details'}>Открыть созданную задачу</Link> :
      (uncertain || (availability?.enabled && availability.candidate)) && <button className="button" type="button" disabled={busy||storageError} onClick={()=>void submit()}>
        {busy?'Отправляем…':uncertain?'Проверить отправку с прежним ключом':stage===1?'Продолжить проверку':'Продолжить после проверки стиля'}
      </button>}
    {uncertain && !taskId && <p>Если первая отправка не дошла до сервера, повторная отправка с тем же ключом создаст задачу.</p>}
    {error && <p role="alert">{error}</p>}
  </details>;
}
