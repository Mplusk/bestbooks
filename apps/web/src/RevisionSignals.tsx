import { useEffect, useRef, useState } from 'react';
import { api } from './api';
import { SemanticPairCheck } from './SemanticPairCheck';
import { ReviewedFactDiff } from './ReviewedFactDiff';

type Quote = { start:number; end:number; quote:string };
type Signal = {kind:string; observation:'changed'|'not_observed'; before_count:number; after_count:number; before_evidence:Quote[]; after_evidence:Quote[]};
type Signals = {status:'needs_review'; complete_scan:boolean; can_reuse_checks:false; signals:Signal[]; automaticStatus:string|null};
const automaticStatuses: Record<string, string> = {
  queued:'Независимое сравнение смысла в очереди.', running:'Две модели проверяют влияние правки на смысл.',
  failed:'Независимое сравнение завершилось ошибкой.', unknown_remote_outcome:'Исход независимого сравнения неизвестен.',
  stale:'Данные независимого сравнения устарели.', unconfirmed:'Независимое сравнение не подтвердило вывод.',
  no_difference_supported:'Две независимые модели не обнаружили значимых изменений в фактах проверенного фрагмента.',
};
const labels:Record<string,string> = {negation:'Отрицания', intention:'Намерения', knowledge:'Знания и предположения', time:'Время', number:'Числа', dialogue:'Прямая речь'};
const object = (v:unknown): v is Record<string,unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const count = (v:unknown):v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0;
function quotes(value:unknown, text:string): value is Quote[] {
  return Array.isArray(value) && value.length <= 12 && value.every(q => object(q) && count(q.start) && count(q.end)
    && q.end >= q.start && q.end <= Array.from(text).length && typeof q.quote === 'string' && q.quote.length > 0
    && q.end - q.start === Array.from(q.quote).length
    && Array.from(text).slice(q.start,q.end).join('') === q.quote);
}
function parse(value:unknown, sceneId:string, before:string, after:string, oldText:string, newText:string):Signals | null {
  if (!object(value) || value.method !== 'revision-impact-v1' || value.scene_id !== sceneId
    || value.before_revision_id !== before || value.after_revision_id !== after || value.semantic_impact !== 'not_checked'
    || value.can_reuse_checks !== false || !object(value.semantic_signals)) return null;
  const s=value.semantic_signals;
  if (s.method !== 'semantic-signals-v1' || s.status !== 'needs_review' || s.can_reuse_checks !== false
    || typeof s.complete_scan !== 'boolean' || !Array.isArray(s.signals) || s.signals.length !== Object.keys(labels).length) return null;
  const seen=new Set<string>();
  for (const x of s.signals) {
    if (!object(x) || typeof x.kind !== 'string' || !Object.hasOwn(labels,x.kind) || seen.has(x.kind)
      || (x.observation !== 'changed' && x.observation !== 'not_observed') || !count(x.before_count) || !count(x.after_count)
      || !quotes(x.before_evidence,oldText) || !quotes(x.after_evidence,newText)
      || x.before_evidence.length > x.before_count || x.after_evidence.length > x.after_count) return null;
    seen.add(x.kind);
  }
  const automatic = value.automatic_comparison;
  const automaticStatus = typeof automatic === 'string' && Object.hasOwn(automaticStatuses, automatic) ? automatic : null;
  return {...s, automaticStatus} as Signals;
}
export function RevisionSignals({projectId, sceneId, revisionId, savedText, disabled}:{projectId:string; sceneId:string; revisionId:string; savedText:string; disabled:boolean}) {
  const [result,setResult]=useState<Signals|null>(null), [error,setError]=useState(''), [busy,setBusy]=useState(false), [noParent,setNoParent]=useState(false);
  const [comparison,setComparison]=useState<{beforeId:string;beforeText:string}|null>(null);
  const generation=useRef(0);
  useEffect(() => { generation.current++; setResult(null); setComparison(null); setError(''); setBusy(false); setNoParent(false); }, [projectId,sceneId,revisionId,savedText,disabled]);
  useEffect(() => () => { generation.current++; }, []);
  async function check() {
    const token=++generation.current;
    setResult(null); setComparison(null); setError(''); setNoParent(false); setBusy(true);
    const path=`/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}`;
    try {
      const history=await api<unknown>(path+'/revisions');
      if (!Array.isArray(history)) throw new Error('История версий повреждена.');
      const rows=history.filter(x=>object(x) && x.id===revisionId);
      if (rows.length!==1 || !object(rows[0]) || rows[0].scene_id!==sceneId || rows[0].text!==savedText
        || !(rows[0].parent_id===null || typeof rows[0].parent_id==='string')) throw new Error('Версия сцены изменилась или история неполна.');
      const parent=rows[0].parent_id;
      if (parent===null) {
        const latest=await api<unknown>(path);
        if (!object(latest) || latest.id!==sceneId || latest.revision_id!==revisionId || latest.text!==savedText)
          throw new Error('Версия сцены изменилась. Обновите редактор и повторите сравнение.');
        if (token===generation.current) setNoParent(true);
        return;
      }
      const parents=history.filter(x=>object(x) && x.id===parent && x.scene_id===sceneId);
      if (parents.length!==1 || !object(parents[0]) || typeof parents[0].text!=='string') throw new Error('Предыдущая версия не найдена.');
      const impact=await api<unknown>(path+'/revision-impact?'+new URLSearchParams({before_revision_id:parent,after_revision_id:revisionId}));
      const parsed=parse(impact,sceneId,parent,revisionId,parents[0].text,savedText);
      if (!parsed) throw new Error('Ответ сравнения неполный или не соответствует версиям.');
      const latest=await api<unknown>(path);
      if (!object(latest) || latest.id!==sceneId || latest.revision_id!==revisionId || latest.text!==savedText)
        throw new Error('Версия сцены изменилась. Обновите редактор и повторите сравнение.');
      if (token===generation.current) { setResult(parsed); setComparison({beforeId:parent,beforeText:parents[0].text}); }
    } catch (e) { if (token===generation.current) setError(e instanceof Error ? e.message : 'Не удалось сравнить версии.'); }
    finally { if (token===generation.current) setBusy(false); }
  }
  const changed=result?.signals.filter(x=>x.observation==='changed') || [];
  return <section aria-label="Предварительное сравнение версий">
    <h3>Что изменилось в тексте</h3>
    <p>Сравнение показывает языковые изменения и результат независимой проверки, если она уже выполнена.</p>
    <button className="button" type="button" disabled={disabled || busy} onClick={()=>void check()}>{busy?'Сравниваем…':'Сравнить с предыдущей версией'}</button>
    {disabled && <p>Сначала сохраните изменения сцены.</p>}
    {error && <p role="alert">{error}</p>}
    {noParent && <p>У этой версии нет предыдущей.</p>}
    {result && !disabled && <div role="status">
      {!result.complete_scan && <p>Проверена только начальная часть длинного текста.</p>}
      <p>Сравнение относится к сохранённой версии на момент проверки. Изменения на сервере после проверки не отслеживаются.</p>
      {result.automaticStatus && <p>{automaticStatuses[result.automaticStatus]}</p>}
      {!changed.length ? <p>Сигналы не найдены. Это не означает, что смысл не изменился.</p> : <ul>{changed.map(x=><li key={x.kind}>
        <strong>{labels[x.kind]}</strong>: до — {x.before_count}, после — {x.after_count}.
        {x.before_evidence.length>0 && <p>До: {x.before_evidence.map((q,i)=><q key={i}>{q.quote} </q>)}</p>}
        {x.after_evidence.length>0 && <p>После: {x.after_evidence.map((q,i)=><q key={i}>{q.quote} </q>)}</p>}
      </li>)}</ul>}
    </div>}
    {comparison && !disabled && <><ReviewedFactDiff projectId={projectId} sceneId={sceneId} beforeId={comparison.beforeId} afterId={revisionId} beforeText={comparison.beforeText} afterText={savedText} disabled={disabled}/>
      <SemanticPairCheck projectId={projectId} sceneId={sceneId} beforeId={comparison.beforeId} afterId={revisionId} beforeText={comparison.beforeText} afterText={savedText} disabled={disabled}/></>}
  </section>;
}
