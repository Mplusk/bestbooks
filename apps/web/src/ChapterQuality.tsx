import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api, json } from './api';
import { criteria } from './QualityPolicy';
import { scoreExplanation } from './scoreExplanation';

type Scene = { scene_id:string; title:string; revision_id:string; locked:boolean };
type Transition = { left_quote:string; right_quote:string; reason:string; status:string };
type Quality = {
  scores:Record<string,number|null>; total:number; thresholds:Record<string,number>;
  minimum:number; blockers:string[]; not_applicable:Record<string,string>;
  evidence:{quote:string; severity:string; explanation:string; recommendation:string; scene_id:string}[];
};
type Audit = {
  id:string; current:boolean; admission_confirmed?:boolean; status:string; error?:string; created_at:string;
  provider:string; model:string; revisions:Scene[];
  audit_phase?:string; primary_status?:string|null; verification_status?:string|null; verification_report?:unknown;
  verification_model?:string|null; verification_provider?:string|null;
  report?:{quality?:Quality; segments?:unknown[]; synthesis?:unknown; output?:{transitions?:Transition[]; _actual_model?:string}};
};
type Data = {title:string; scenes:Scene[]; reports:Audit[]};
const labels:Record<string,string> = {
  PASS:'Проверка пройдена', FAIL:'Нужна редактура', INCONCLUSIVE:'Недостаточно подтверждений',
  queued:'В очереди', running:'Идёт проверка', paused_stale:'Данные изменились',
  paused_provider:'Модель недоступна', unknown_remote_outcome:'Неизвестно, завершён ли запрос',
};
function download(title:string, row:Audit, markdown:boolean) {
  const data=JSON.stringify({title,...row},null,2);
  const safe=(s:string)=>s.replace(/[<>&\\`*_{}[\]()#+.!|~-]/g,'\\$&');
  const state = row.status === 'PASS' && row.admission_confirmed !== true ? 'Проверка не подтверждена для допуска' : (labels[row.status]??row.status);
  const body=markdown ? ['# '+safe(title),safe(state), scoreExplanation,
    ...row.revisions.map(s=>safe(s.title)+' · '+s.revision_id),
    ...criteria.map(([k,n])=>n+' · '+(row.report?.quality?.scores[k]??'—')),
    ...(row.report?.quality?.evidence??[]).map(f=>safe([f.quote,f.explanation,f.recommendation].join(' — '))),
    '## Полный отчёт',...data.split('\n').map(line=>'    '+line)].join('\n\n') : data;
  const url=URL.createObjectURL(new Blob([body],{type:markdown?'text/markdown':'application/json'}));
  const a=document.createElement('a');a.href=url;a.download='chapter-'+row.id+(markdown?'.md':'.json');a.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}
export function ChapterResult({title,row}:{title:string;row:Audit}) {
  const q=row.report?.quality;
  const second = row.verification_report && typeof row.verification_report === 'object' && !Array.isArray(row.verification_report)
    ? row.verification_report as {quality?:Quality} : null;
  return <article className="quality-report">
    <strong>{row.status === 'PASS' && row.admission_confirmed !== true ? 'Проверка не подтверждена для допуска' : (labels[row.status]??row.status)}</strong>
    {!row.current && <p className="notice">Историческая оценка. Актуальность не подтверждена.</p>}
    {row.current && row.status === 'PASS' && row.admission_confirmed !== true && <p className="notice">Совпадение текста не подтверждает независимую слепую проверку. Для допуска нужна новая актуальная проверка.</p>}
    <p>{new Date(row.created_at).toLocaleString('ru-RU')} · {row.provider} · {row.report?.output?._actual_model||row.model}</p>
    {row.audit_phase === 'verification' && <p>Повторная независимая проверка ещё не завершена.</p>}
    {row.primary_status && <p>Первая оценка: {labels[row.primary_status] || row.primary_status}. Повторная оценка: {row.verification_status ? (labels[row.verification_status] || row.verification_status) : 'ещё нет результата'}.</p>}
    {row.verification_model && <p>Вторая модель: {row.verification_model}{row.verification_provider ? ` · ${row.verification_provider}` : ''}.</p>}
    {row.error && <p className="error">{row.error}</p>}
    {row.report?.segments && <p>Проверка по целым сценам · {row.report.segments.length} из {row.revisions.length}.
      {' '}{row.report.synthesis ? 'Итоговая оценка учитывает отчёты всех сцен и отрывки на стыках.' : 'Итоговая оценка пока не подтверждена.'}</p>}
    {q && <>
      <h4>Оценка главы · {q.total} из 100</h4>
      <p>{scoreExplanation}</p>
      <table><thead><tr><th>Критерий</th><th>Баллы</th><th>Порог</th></tr></thead>
        <tbody>{criteria.map(([k,n])=><tr key={k}><th scope="row">{n}</th>
          <td>{q.scores[k]??q.not_applicable[k]??'—'}</td><td>{q.scores[k]==null?'—':q.thresholds[k]}</td></tr>)}</tbody>
        <tfoot><tr><th>Итог</th><td>{q.total}</td><td>{q.minimum}</td></tr></tfoot>
      </table>
      {q.blockers.length>0 && <p>Мешают принятию оценки · {q.blockers.join(', ')}</p>}
      {q.evidence.map((f,i)=><details key={i}><summary>{row.revisions.find(s=>s.scene_id===f.scene_id)?.title} · {f.severity}</summary>
        <blockquote>{f.quote}</blockquote><p>{f.explanation}</p><p>{f.recommendation}</p></details>)}
      {row.report?.output?.transitions?.map((t,i)=><details key={i}><summary>{row.revisions[i]?.title} → {row.revisions[i+1]?.title} · {labels[t.status]??t.status}</summary>
        <blockquote>{t.left_quote}</blockquote><blockquote>{t.right_quote}</blockquote><p>{t.reason}</p></details>)}
    </>}
    <details><summary>Версии и доказательства</summary>
      {row.revisions.map(s=><p key={s.scene_id}>{s.title} · {s.revision_id}</p>)}
      <pre>{JSON.stringify(row.report,null,2)}</pre></details>
    {row.verification_report != null && <details><summary>Результат второй модели</summary>
      <p>Заключение относится к тому же снимку главы.</p>
      {second?.quality && <>{!q && <p>{scoreExplanation}</p>}<p>Оценка главы: {second.quality.total} из 100.</p>
        {second.quality.blockers?.map((b, i) => <p key={i}>{b}</p>)}
        {second.quality.evidence?.map((f, i) => <div key={i}><blockquote>{f.quote}</blockquote><p>{f.explanation}</p><p>{f.recommendation}</p></div>)}
      </>}
      <details><summary>Технические данные второй проверки</summary><pre>{JSON.stringify(row.verification_report,null,2)}</pre></details></details>}
    <div className="row-actions">
      <button className="button" onClick={()=>download(title,row,true)}>Отчёт главы в Markdown</button>
      <button className="button" onClick={()=>download(title,row,false)}>Отчёт главы в JSON</button>
    </div>
  </article>;
}

export function ChapterQuality({base,chapterId,sceneIds}:{base:string;chapterId:string;sceneIds:string[]}) {
  const path=base+'/chapters/'+encodeURIComponent(chapterId)+'/quality';
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const query=useQuery({queryKey:['chapter-quality',path,sceneIds.join(',')],queryFn:()=>api<Data>(path),
    refetchInterval:q=>['queued','running'].includes(q.state.data?.reports[0]?.status??'')?3500:false});
  const data=query.data;
  async function submit(protect:boolean,scene_id?:string) {
    if (!data) return;
    setBusy(true);setError('');
    try {
      await api(path+(protect?'/protect':''),json(protect?{expected_revisions:Object.fromEntries(data.scenes.map(s=>[s.scene_id,s.revision_id])),scene_id}:{}));
      await query.refetch();
    } catch(e){setError(e instanceof Error?e.message:'Операция не выполнена');}
    finally{setBusy(false);}
  }
  return <section className="campaign-form">
    <h3>Литературная оценка главы</h3>
    <p>Две разные модели проверят текущие версии основной ветки и переходы. Обе получат текст главы и контекст. Для длинной главы возможны отдельные платные запросы по каждой сцене и итоговая проверка по отчётам и отрывкам. Рукопись останется без изменений.</p>
    {query.error && <p className="error">Не удалось получить свежую оценку.</p>}
    {error && <p role="alert" className="error">{error}</p>}
    <div className="row-actions">
      <button className="button" disabled={busy||!data?.scenes.length||['queued','running'].includes(data.reports[0]?.status??'')} onClick={()=>submit(false)}>Оценить главу целиком</button>
      <button className="button" disabled={busy||query.isFetching} onClick={()=>query.refetch()}>Обновить результаты</button>
    </div>
    {data && !query.error && <>
      <details><summary>Защита главы и отдельных сцен</summary>
        <p>Закрепляется весь текущий текст выбранных сцен. Добавленные позже сцены нужно закрепить отдельно. Снять защиту можно в редакторе сцены. После изменения защиты повторите проверки.</p>
        <button className="button" disabled={busy||!data.scenes.some(s=>!s.locked)} onClick={()=>submit(true)}>Защитить все текущие сцены главы</button>
        {data.scenes.map(s=><div key={s.scene_id} className="chapter-scene"><span>{s.title}</span>
          <button className="button" disabled={busy||s.locked} onClick={()=>submit(true,s.scene_id)}>{s.locked?'Текст защищён':'Защитить сцену'}</button></div>)}
      </details>
      {data.reports[0] && <ChapterResult row={data.reports[0]} title={data.title}/>}
      {data.reports.length>1 && <details><summary>Предыдущие проверки главы</summary>{data.reports.slice(1).map(row=><ChapterResult key={row.id} row={row} title={data.title}/>)}</details>}
    </>}
  </section>;
}
