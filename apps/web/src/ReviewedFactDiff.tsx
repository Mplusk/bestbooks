import { useEffect, useRef, useState } from 'react';
import { api } from './api';
import { SemanticFactCheck } from './SemanticFactCheck';

type Fact = {subject:string; predicate:string; value:string; modality:string; holder:string|null; basis_event_id:string|null; quote:string};
type Difference = {observation:'changed'|'no_difference_detected'; added:Fact[]; removed:Fact[]; added_count:number; removed_count:number; truncated:boolean};
const object=(value:unknown):value is Record<string,unknown> => !!value && typeof value==='object' && !Array.isArray(value);
const count=(value:unknown):value is number => typeof value==='number' && Number.isSafeInteger(value) && value>=0;
const modalities:Record<string,string>={narrated_observation:'событие',narrated_intention:'намерение',belief:'мнение или предположение',dialogue:'слова персонажа',plan:'план',uncertain_memory:'неточное воспоминание',author_declaration:'решение автора'};
const predicates:Record<string,string>={action:'действие',intention:'намерение',story_event:'сюжетное событие',scene_occurrence:'событие сцены'};
function fact(value:unknown, text:string):value is Fact {
  if (!object(value) || !['subject','predicate','value','modality','quote'].every(k=>typeof value[k]==='string' && !!(value[k] as string).trim())
    || !(value.holder===null || typeof value.holder==='string')
    || !(value.basis_event_id===null || typeof value.basis_event_id==='string')) return false;
  const quote=value.quote as string, at=text.indexOf(quote);
  return at>=0 && text.indexOf(quote,at+1)<0;
}
const reasons:Record<string,string>={
  change_at_least_five_percent:'Правка составляет не менее 5% текста; для неё нужна полная повторная проверка.',
  review_missing_or_not_passed:'Для обеих версий нужны завершённые проверки без замечаний.',
  current_context_changed:'Контекст сцены изменился после проверки. Проведите новую проверку.',
  context_changed:'Контексты двух проверок различаются. Проведите проверку с актуальным контекстом.',
  unverified_model:'Не подтверждены модели, участвовавшие в проверках.',
  unverified_extraction_or_review:'Не подтверждены цитаты, извлечение или независимые проверяющие.',
  fresh_review_missing:'Не найдены новые проверки для обеих версий.',
  review_run_missing_or_ambiguous:'Не удалось однозначно связать отчёт с проверкой.',
  review_source_mismatch:'Исходные данные проверки отличаются от версии сцены.',
};
function parse(value:unknown, beforeId:string, afterId:string, beforeReport:string, afterReport:string, beforeText:string, afterText:string):Difference|null {
  if (!object(value) || value.method!=='semantic-diff-guard-preview-v1' || value.can_reuse_checks!==false
    || value.status!=='stale' || value.canon_changed!==false || value.before_revision_id!==beforeId || value.after_revision_id!==afterId
    || value.before_report_id!==beforeReport || value.after_report_id!==afterReport || !object(value.fact_difference)) return null;
  const d=value.fact_difference;
  if (d.method!=='reviewed-fact-diff-v1' || (d.observation!=='changed' && d.observation!=='no_difference_detected')
    || !count(d.added_count) || !count(d.removed_count) || typeof d.truncated!=='boolean'
    || !Array.isArray(d.added) || !Array.isArray(d.removed) || d.added.length>50 || d.removed.length>50
    || d.added.length>d.added_count || d.removed.length>d.removed_count
    || !d.added.every(item=>fact(item,afterText)) || !d.removed.every(item=>fact(item,beforeText))
    || (d.observation==='no_difference_detected' && (d.added_count!==0 || d.removed_count!==0))
    || (d.observation==='changed' && d.added_count+d.removed_count===0)
    || d.truncated!==(d.added_count>50 || d.removed_count>50)
    || d.added.length!==Math.min(d.added_count,50) || d.removed.length!==Math.min(d.removed_count,50)) return null;
  return d as Difference;
}

export function ReviewedFactDiff({projectId,sceneId,beforeId,afterId,beforeText,afterText,disabled}:
  {projectId:string;sceneId:string;beforeId:string;afterId:string;beforeText:string;afterText:string;disabled:boolean}) {
  const [result,setResult]=useState<Difference|null>(null),[message,setMessage]=useState(''),[busy,setBusy]=useState(false);
  const [reports,setReports]=useState<{before:string;after:string}|null>(null);
  const generation=useRef(0);
  useEffect(()=>{generation.current++;setResult(null);setReports(null);setMessage('');setBusy(false);},[projectId,sceneId,beforeId,afterId,beforeText,afterText,disabled]);
  useEffect(()=>()=>{generation.current++;},[]);
  async function check() {
    const token=++generation.current;
    setResult(null);setReports(null);setMessage('');setBusy(true);
    const path=`/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}`;
    try {
      const checks=await api<unknown>(path+'/checks');
      if (!Array.isArray(checks)) throw new Error('История проверок недоступна.');
      const find=(id:string)=>checks.find(x=>object(x) && x.scene_id===sceneId && x.revision_id===id && x.status==='PASS'
        && typeof x.id==='string' && x.id && object(x.coverage) && x.coverage.kind==='final_validation'
        && (x.coverage.branch_id===null || x.coverage.branch_id===undefined));
      const old=find(beforeId), current=find(afterId);
      if (!object(old) || !object(current)) throw new Error('Для обеих версий нужны завершённые проверки сцены.');
      const query=new URLSearchParams({before_revision_id:beforeId,after_revision_id:afterId,before_report_id:String(old.id),after_report_id:String(current.id)});
      const response=await api<unknown>(path+'/semantic-diff-guard?'+query);
      const parsed=parse(response,beforeId,afterId,String(old.id),String(current.id),beforeText,afterText);
      if (!parsed) throw new Error(object(response) && typeof response.reason==='string' && Object.hasOwn(reasons,response.reason)
        ? reasons[response.reason] : 'Сравнение недоступно: проверка версий, контекста или источников не подтверждена.');
      const latest=await api<unknown>(path);
      if (!object(latest) || latest.id!==sceneId || latest.revision_id!==afterId || latest.text!==afterText)
        throw new Error('Версия сцены изменилась. Обновите редактор.');
      if(token===generation.current){setResult(parsed);setReports({before:String(old.id),after:String(current.id)});}
    } catch (error) {if(token===generation.current)setMessage(error instanceof Error?error.message:'Не удалось сравнить факты.');}
    finally {if(token===generation.current)setBusy(false);}
  }
  const list=(items:Fact[])=><ul>{items.map((item,index)=><li key={index}><strong>{item.subject}: {item.value}</strong>
    <p>Признак: {predicates[item.predicate] || item.predicate}; тип: {modalities[item.modality] || item.modality}{item.holder ? `; носитель знания: ${item.holder}` : ''}</p>
    {item.basis_event_id && <p>Связано с событием: {item.basis_event_id}</p>}<p><q>{item.quote}</q></p></li>)}</ul>;
  return <section aria-label="Сравнение проверенных фактов">
    <h4>Факты до и после правки</h4>
    <p>Сравниваются только результаты существующих проверок; новых вызовов ИИ нет.</p>
    <button className="button" type="button" disabled={disabled||busy} onClick={()=>void check()}>{busy?'Сравниваем…':'Сравнить проверенные факты'}</button>
    {message && <p role="alert">{message}</p>}
    {result && !disabled && <div role="status">
      <p>Результат относится к сохранённой версии и контексту на момент сравнения. Разница может быть результатом пропуска при извлечении. Совпадение не доказывает неизменность смысла; старые проверки не переносятся.</p>
      {result.observation==='no_difference_detected' ? <p>Различий в извлечённых фактах не найдено.</p> : <>
        <p>Исчезло: {result.removed_count}; добавлено: {result.added_count}.</p>
        {result.removed.length>0 && <><h5>В предыдущей версии</h5>{list(result.removed)}</>}
        {result.added.length>0 && <><h5>В текущей версии</h5>{list(result.added)}</>}
        {result.truncated && <p>Показаны первые 50 фактов каждой группы. Полные результаты доступны в отчётах проверок.</p>}
      </>}
      {reports && !result.truncated && <SemanticFactCheck projectId={projectId} sceneId={sceneId}
        beforeId={beforeId} afterId={afterId} beforeReport={reports.before} afterReport={reports.after}
        beforeText={beforeText} afterText={afterText} disabled={disabled}/>}
    </div>}
  </section>;
}
