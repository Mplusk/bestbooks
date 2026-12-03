import {useState} from 'react';
import {api,json} from './api';
import {ExternalOrigin} from './ExternalOrigin';
import {TextRu} from './TextRu';

type Passage={title:string;book?:string;quote:string;start:number;end:number;revision_id:string};
type Match={kind:string;a:Passage;b:Passage;similarity?:number;words?:number};
type Report={checked_at:string;documents:number;minimum_words:number;lexical_status:string;matches:Match[];
  semantic:{status:string;matches:Match[];reason?:string};limitations:string[];
  same_book_revisions?:boolean;
  diagnostics:{title:string;words:number;sentence_sd:number|null;revision_id:string;
    instruction_hints?:{count:number;examples:{start:number;end:number;quote:string}[]};origin:{
    conditional_entropy_bits:number|null;paragraph_length_cv:number|null;
    markers:Record<string,{count:number;examples:{quote:string;start:number}[]}>;
    limitations:string[];version:string;
  }}[]};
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
    <p>Отчёт сохраняется в книге вместе с найденными цитатами. Текст эталона целиком не сохраняется отдельным документом.</p>
    <button className="button" disabled={busy} onClick={async()=>{
      setBusy(true);setError('');setReport(undefined);
      try{const saved=await api<Report|null>(base+'/lqe/originality');
        if(saved)setReport(saved);else setError('Сохранённых отчётов пока нет.')}
      catch{setError('Не удалось получить отчёт.')}finally{setBusy(false)}
    }}>Последний сохранённый отчёт</button>
    {error&&<p role="alert">{error}</p>}
    {report&&<>
      <p>Снимок от {new Date(report.checked_at).toLocaleString('ru-RU')}. Другие источники могли измениться.</p>
      {report.same_book_revisions===false&&<p role="alert">После проверки изменился состав сцен или их версии.</p>}
      <p>Источников в сравнении — {report.documents}. Совпадения от {report.minimum_words} слов — {states[report.lexical_status]}. Векторное сравнение — {states[report.semantic.status]}. {report.semantic.reason}</p>
      {report.limitations.map(x=><p className="muted" key={x}>{x}</p>)}
      <h4>Возможные обращения к модели в рукописи</h4>
      <p>Локальный поиск отмечает отдельные русские и английские обороты. Он может пропустить инструкцию или отметить реплику героя. Цитаты остаются текстом. Оценка и рукопись не меняются.</p>
      {(!report.diagnostics.length || report.diagnostics.some(d=>!d.instruction_hints))
        ? <p>В отчёте нет полной диагностики обращений. Повторите поиск для заполненных сцен.</p>
        : <p>Совпадений с шаблонами — {report.diagnostics.reduce((n,d)=>n+(d.instruction_hints?.count??0),0)}.</p>}
      {report.diagnostics.map(d=>d.instruction_hints?.count ? <div className="notice" key={d.revision_id}>
        <strong>Проверьте контекст · {d.title} · {d.instruction_hints.count}</strong>
        <p>Версия {d.revision_id}. Показаны первые {d.instruction_hints.examples.length}.</p>
        {d.instruction_hints.examples.map(e=><blockquote key={e.start}>Символы {e.start+1}–{e.end} · {e.quote}</blockquote>)}
      </div> : null)}
      <h4>Найдено фрагментов — {report.matches.length+report.semantic.matches.length}</h4>
      {[...report.matches,...report.semantic.matches].map((m,i)=><details key={i}><summary>{m.a.title} / {m.b.title} · {m.kind==='semantic'?'косинусное сходство '+m.similarity:m.kind==='exact'?'дословно':'одинаковые слова'} {m.words}</summary>
        {[m.a,m.b].map((p,j)=><div key={j}><small>{p.book} · {p.title} · символы {p.start}–{p.end}</small><blockquote>{p.quote}</blockquote></div>)}</details>)}
      <h4>Ритм сцен</h4>
      <p>Разброс длины предложений измеряется стандартным отклонением в словах. Этот локальный отчёт не вызывает внешние детекторы.</p>
      {report.diagnostics.map(d=><details key={d.revision_id}><summary>{d.title} · {d.words} слов · разброс {d.sentence_sd?.toFixed(1)??'нет данных'}</summary>
        <p>{d.origin.version} · версия сцены {d.revision_id}</p>
        <p>Условная энтропия соседних слов в битах — {d.origin.conditional_entropy_bits??'мало данных'}. Коэффициент вариации длины абзацев — {d.origin.paragraph_length_cv?.toFixed(2)??'мало данных'}.</p>
        {Object.entries(d.origin.markers).map(([k,m])=><p key={k}>{k==='formal'?'Формальные обороты':'Пояснения'} — {m.count}. {m.examples.map(e=>'«'+e.quote+'» ('+(e.start+1)+')').join(', ')}</p>)}
        {d.origin.limitations.map(x=><p className="muted" key={x}>{x}</p>)}
      </details>)}
      <button type="button" className="button" onClick={()=>{
        const url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}));
        const a=document.createElement('a');a.href=url;a.download='originality.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
      }}>Скачать отчёт JSON</button>
    </>}
    <ExternalOrigin base={base}/>
    <TextRu key={base} base={base}/>
  </details>
}
