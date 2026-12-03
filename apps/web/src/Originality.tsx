import {useState} from 'react';
import {api,json} from './api';

type Passage={title:string;book?:string;quote:string;start:number;end:number;revision_id:string};
type Match={kind:string;a:Passage;b:Passage;similarity?:number;words?:number};
type Report={checked_at:string;documents:number;minimum_words:number;lexical_status:string;matches:Match[];
  semantic:{status:string;matches:Match[];reason?:string};limitations:string[];
  diagnostics:{title:string;words:number;sentence_sd:number|null;revision_id:string}[]};
const states:Record<string,string>={COMPLETE:'выполнено',PARTIAL:'частично',NOT_RUN:'не выполнено'};
export function Originality({base}:{base:string}){
  const [report,setReport]=useState<Report>();
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  return <details className="quality-report"><summary>Совпадения, повторы и ритм</summary>
    <p>Поиск в текущем проекте выполняется на сервере без отправки рукописи внешним сервисам.</p>
    <form onChange={()=>setReport(undefined)} onSubmit={async e=>{
      e.preventDefault(); const f=new FormData(e.currentTarget); setBusy(true);setError('');setReport(undefined);
      try{setReport(await api<Report>(base+'/lqe/originality',json({other_projects:f.has('others'),reference:f.get('reference'),reference_title:f.get('title')})))}
      catch(err){setError(err instanceof Error?err.message:'Проверка не выполнена')}finally{setBusy(false)}
    }}>
      <fieldset disabled={busy}>
        <label><input name="others" type="checkbox"/> Включить другие проекты моей библиотеки</label>
        <label>Название эталона<input name="title" maxLength={200} defaultValue="Эталон автора"/></label>
        <label>Текст для сравнения, если есть<textarea name="reference" maxLength={300000} rows={3}/></label>
        <button className="button">{busy?'Проверяем…':'Найти совпадения'}</button>
      </fieldset>
    </form>
    {error&&<p role="alert">{error}</p>}
    {report&&<>
      <p>Источников в сравнении — {report.documents}. Совпадения от {report.minimum_words} слов — {states[report.lexical_status]}. Векторное сравнение — {states[report.semantic.status]}. {report.semantic.reason}</p>
      {report.limitations.map(x=><p className="muted" key={x}>{x}</p>)}
      <h4>Найдено фрагментов — {report.matches.length+report.semantic.matches.length}</h4>
      {[...report.matches,...report.semantic.matches].map((m,i)=><details key={i}><summary>{m.a.title} / {m.b.title} · {m.kind==='semantic'?'косинусное сходство '+m.similarity:m.kind==='exact'?'дословно':'одинаковые слова'} {m.words}</summary>
        {[m.a,m.b].map((p,j)=><div key={j}><small>{p.book} · {p.title} · символы {p.start}–{p.end}</small><blockquote>{p.quote}</blockquote></div>)}</details>)}
      <h4>Ритм сцен</h4>
      <p>Разброс длины предложений измеряется стандартным отклонением в словах. Внешние детекторы не запускались.</p>
      {report.diagnostics.map(d=><p key={d.revision_id}>{d.title} · {d.words} слов · разброс {d.sentence_sd?.toFixed(1)??'нет данных'}</p>)}
      <button type="button" className="button" onClick={()=>{
        const url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}));
        const a=document.createElement('a');a.href=url;a.download='originality.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
      }}>Скачать отчёт JSON</button>
    </>}
  </details>
}
