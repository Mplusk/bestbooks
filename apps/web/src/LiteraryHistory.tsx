import {useState} from 'react';
import {useQuery,useQueryClient} from '@tanstack/react-query';
import {api,json} from './api';
type Issue={id:string;criterion:string;severity:string;quote:string;explanation:string;recommendation:string;revision_id:string};
type Decision={id:string;target:string;reason:string;action:string;at:string};
type Row={id:string;title:string;scene_id:string;kind:string;current:string;accepted:string;branch:string|null;revision_id:string;created_at:number;status:string;
  comparison?:{original:string;replacement:string;goal:string};issues:Issue[];decisions:Decision[];
  scores:{revision_id:string;total:number;model:string}[]};
const labels:Record<string,string>={apply:'Применить к черновику',reject:'Отклонить',false_positive:'Ложное замечание',confirm:'Подтвердить замечание',reopen:'Вернуть на рассмотрение'};
export function LiteraryHistory({base,project}:{base:string;project:string}){
 const [open,setOpen]=useState(false),[severity,setSeverity]=useState(''),[criterion,setCriterion]=useState(''),[message,setMessage]=useState(''),[busy,setBusy]=useState(false);
 const client=useQueryClient();
 const data=useQuery({queryKey:['literary-history',base],queryFn:()=>api<Row[]>(base+'/lqe/history'),enabled:open});
 function actions(r:Row,target:string,revision:string){
   const decisions=r.decisions.filter(d=>d.target===target);
   const choices=target==='comparison'?(r.status==='succeeded'?['apply','reject']:['reject']):['confirm','false_positive','reopen'];
   return <>{decisions.map(d=><p key={d.id}>{new Date(d.at).toLocaleString('ru-RU')} · {labels[d.action]} · {d.reason}</p>)}
   {!r.branch&&r.current===revision&&<form onSubmit={async e=>{
     e.preventDefault();const f=new FormData(e.currentTarget);setBusy(true);setMessage('');
     try{const result=await api<{result_id:string|null}>('/projects/'+project+'/scenes/'+r.scene_id+'/lqe/'+r.id+'/decisions',json({
       target,revision_id:revision,previous_id:decisions.at(-1)?.id??null,action:f.get('action'),reason:f.get('reason')
     }));setMessage(result.result_id?'Создан новый черновик. Повторите проверки сцены.':'Решение записано. Результаты проверок сохранены.');
     await client.invalidateQueries();}
     catch(err){setMessage(err instanceof Error?err.message:'Не удалось записать решение')}finally{setBusy(false)}
   }}><label>Решение<select required name="action" defaultValue=""><option value="">Выберите решение</option>{choices.map(k=><option key={k} value={k}>{labels[k]}</option>)}</select></label>
   <label>Обоснование<input required name="reason" maxLength={2000}/></label><button disabled={busy} className="button">Сохранить решение</button></form>}</>
 }
 const issues=data.data?.flatMap(r=>r.issues)??[];
 return <details className="quality-report" onToggle={e=>setOpen(e.currentTarget.open)}><summary>История оценок и решения автора</summary>
 <p>Применение создаёт новый черновик. Для принятия в канон нужны отдельные проверки. Пометка ложного замечания сохраняет исходный отчёт.</p>
 <button className="button" onClick={()=>data.refetch()}>Обновить историю</button>
 {data.error&&<p role="alert">История недоступна</p>}
 {message&&<p role="status">{message}</p>}
 {data.data&&<>
 <label>Серьёзность<select value={severity} onChange={e=>setSeverity(e.target.value)}><option value="">Все</option>{Array.from(new Set(issues.map(i=>i.severity))).map(k=><option key={k}>{k}</option>)}</select></label>
 <label>Критерий<select value={criterion} onChange={e=>setCriterion(e.target.value)}><option value="">Все</option>{Array.from(new Set(issues.map(i=>i.criterion))).map(k=><option key={k}>{k}</option>)}</select></label>
 {data.data.map(r=>{
   const filtered=r.issues.filter(i=>(!severity||i.severity===severity)&&(!criterion||i.criterion===criterion));
   if((severity||criterion)&&!filtered.length)return null;
   return <details key={r.id}><summary>{r.title} · {new Date(r.created_at*1000).toLocaleString('ru-RU')} · {r.comparison?'Сравнение':r.scores.map(s=>s.total).join(' → ')||'Нет оценки'} · {r.status}</summary>
   {r.scores.map((s,i)=><p key={i}>{s.model} · {s.total} из 100 · {s.revision_id===r.current?'текущая':'предыдущая'} версия {s.revision_id} {s.revision_id===r.accepted?'· принята':''}</p>)}
   {r.comparison&&<><p>{r.comparison.goal}</p><del>{r.comparison.original}</del> → <ins>{r.comparison.replacement}</ins>{actions(r,'comparison',r.revision_id)}</>}
   {filtered.map(i=><section key={i.id}><h4>{i.criterion} · {i.severity}</h4><blockquote>{i.quote}</blockquote><p>{i.explanation}</p><p>{i.recommendation}</p>{actions(r,i.id,i.revision_id)}</section>)}</details>
 })}
 </>}</details>
}
