import {useState} from 'react';
import {useQuery} from '@tanstack/react-query';
import {api,json} from './api';

type State={enabled:boolean;required:boolean;fingerprint:string;characters:number;current:boolean;
  latest:null|{id:string;checked_at:string;status:string;classification?:string;limitations:string;reason?:string}};
export function ExternalOrigin({base}:{base:string}){
  const path=base+'/lqe/external-origin';
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const query=useQuery({queryKey:['external-origin',path],queryFn:()=>api<State>(path)});
  const data=query.data;
  if(!data)return <p>{query.error?'Не удалось проверить подключение GPTZero.':'Проверяем доступность GPTZero…'}</p>;
  const r=data.latest;
  return <section><h4>Внешняя диагностика GPTZero</h4>
    <p>{data.enabled?'Сервис подключён.':'Сервис не настроен.'} {data.required?'Проверка обязательна для выпуска.':'Проверка необязательна.'} Результат не меняет оценки и не запускает редактуру.</p>
    {r?<details><summary>{new Date(r.checked_at).toLocaleString('ru-RU')} · {data.current?'текущая версия':'предыдущая версия'} · {r.classification??(r.status==='PENDING'?'ответ пока не получен':'нет заключения')}</summary>
      <p>{r.reason} {r.limitations}</p><pre>{JSON.stringify(r,null,2)}</pre></details>:<p>Сохранённых результатов нет.</p>}
    {data.enabled&&<form key={data.fingerprint} onSubmit={async e=>{
      e.preventDefault();const f=e.currentTarget;setBusy(true);setError('');
      try{await api(path,json({send_to:'GPTZero',fingerprint:data.fingerprint,previous_id:r?.id??null}));await query.refetch()}
      catch{setError('Не удалось подтвердить проверку. Обновите отчёт перед повтором.');await query.refetch()}
      finally{f.reset();setBusy(false)}
    }}>
      <label><input required type="checkbox"/> Разрешаю отправить полный текст текущих сцен ({data.characters} символов) стороннему сервису GPTZero. Запрос может быть платным.</label>
      <button className="button" disabled={busy||!data.characters||data.characters>150000}>Отправить книгу в GPTZero</button>
    </form>}
    {error&&<p role="alert">{error}</p>}
  </section>
}
