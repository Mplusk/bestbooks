import {useEffect, useState} from 'react';
import {api, json} from './api';

type State={available:false}|{available:true; fence_id:string; attested:boolean};
const object=(value:unknown):value is Record<string,unknown>=>!!value && typeof value==='object' && !Array.isArray(value);

export function BatchWriterRecovery({runId,kind='batch'}:{runId:string;kind?:'batch'|'specialist'}) {
  const [state,setState]=useState<State|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const [confirmed,setConfirmed]=useState(false),[attestation,setAttestation]=useState('');
  const path='/jobs/'+encodeURIComponent(runId)+(kind==='specialist'?'/specialist-source-recovery':'/batch-writer-recovery');
  useEffect(()=>{
    let active=true;
    setState(null);setError('');setConfirmed(false);setAttestation('');
    api<unknown>(path).then(value=>{
      if (!object(value) || typeof value.available!=='boolean') throw new Error('Некорректный ответ');
      if (value.available && (typeof value.fence_id!=='string' || !value.fence_id || typeof value.attested!=='boolean'))
        throw new Error('Некорректный ответ');
      if(active)setState(value as State);
    }).catch(()=>{if(active)setError('Не удалось проверить блокировку задания.');});
    return ()=>{active=false;};
  },[path]);
  async function submit(){
    if (!state?.available || state.attested || busy || !confirmed || attestation.trim().length<30) return;
    setBusy(true);setError('');
    try {
      const value=await api<unknown>(path,
        json({fence_id:state.fence_id,confirmed_stopped:true,attestation:attestation.trim()}));
      if(!object(value) || value.fence_id!==state.fence_id || value.status!=='unknown_remote_outcome' || value.retried!==false)
        throw new Error('Сервер не подтвердил запись');
      setState({...state,attested:true});setAttestation('');setConfirmed(false);
    } catch(e){setError(e instanceof Error?e.message:'Не удалось сохранить подтверждение.');}
    finally{setBusy(false);}
  }
  if (!state?.available) return error ? <p role="alert">{error}</p> : null;
  return <section aria-label={kind==='specialist'?'Неизвестный исход защищённого запроса':'Неизвестный исход пакетного запроса'}>
    <h3>Исход запроса неизвестен</h3>
    <p>Перед снятием блокировки самостоятельно остановите все старые исполнители и проверьте, что они больше не могут отправить запрос или обработать ответ. Время ожидания не подтверждает остановку.</p>
    <p>Подтверждение снимет блокировку данных{kind==='specialist'?' и настроек':''}. Исход запроса останется неизвестным, повторная отправка не произойдёт.</p>
    {state.attested ? <p role="status">Подтверждение остановки сохранено. Результат запроса по-прежнему неизвестен.</p> : <>
      <label><input type="checkbox" checked={confirmed} onChange={event=>setConfirmed(event.target.checked)} /> Я остановил все старые исполнители и проверил их остановку.</label>
      <label>Как проверена остановка <textarea value={attestation} maxLength={2000} onChange={event=>setAttestation(event.target.value)} /></label>
      <p>Опишите проверку не менее чем 30 символами.</p>
      <button type="button" className="button" disabled={busy || !confirmed || attestation.trim().length<30} onClick={()=>void submit()}>
        {busy?'Сохраняем…':'Подтвердить остановку'}
      </button>
    </>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
