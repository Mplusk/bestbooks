// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen} from '@testing-library/react';
import {ReviewedFactDiff} from './ReviewedFactDiff';

const before='Тим решил показать письмо.', after='Тим показал письмо.';
const checks=[{id:'one',scene_id:'s',revision_id:'a',status:'PASS',coverage:{kind:'final_validation',branch_id:null}},
  {id:'two',scene_id:'s',revision_id:'b',status:'PASS',coverage:{kind:'final_validation',branch_id:null}}];
const assertion=(quote:string,modality:string)=>({subject:'Тим',predicate:'action',value:'показать письмо',modality,holder:null,basis_event_id:null,quote});
const response=()=>({method:'semantic-diff-guard-preview-v1',status:'stale',canon_changed:false,can_reuse_checks:false,before_revision_id:'a',after_revision_id:'b',before_report_id:'one',after_report_id:'two',
  fact_difference:{method:'reviewed-fact-diff-v1',observation:'changed',added_count:1,removed_count:1,truncated:false,
    removed:[assertion(before,'narrated_intention')],added:[assertion(after,'narrated_observation')]}});
function show(){return render(<ReviewedFactDiff projectId="p" sceneId="s" beforeId="a" afterId="b" beforeText={before} afterText={after} disabled={false}/>);}
afterEach(()=>{cleanup();sessionStorage.clear();vi.unstubAllGlobals();});
it('shows verified changes and their quotes without starting an AI task',async()=>{
  const paths:string[]=[];
  vi.stubGlobal('fetch',vi.fn(async (url:string)=>{paths.push(url);return Response.json(url.endsWith('/checks')?checks:url.includes('/semantic-diff-guard?')?response():{id:'s',revision_id:'b',text:after});}));
  show();fireEvent.click(screen.getByText('Сравнить проверенные факты'));
  expect(await screen.findByText('Исчезло: 1; добавлено: 1.')).toBeTruthy();
  expect(screen.getByText('Признак: действие; тип: намерение')).toBeTruthy();
  expect(screen.getByText('Признак: действие; тип: событие')).toBeTruthy();
  expect(screen.getByText(before)).toBeTruthy();expect(screen.getByText(after)).toBeTruthy();
  expect(paths).toHaveLength(3);expect(paths.every(x=>!x.includes('/semantic-pair'))).toBe(true);
});
it('does not present a fabricated quotation as checked evidence',async()=>{
  const bad=response();bad.fact_difference.added[0].quote='выдуманная цитата';
  vi.stubGlobal('fetch',vi.fn(async (url:string)=>Response.json(url.endsWith('/checks')?checks:bad)));
  show();fireEvent.click(screen.getByText('Сравнить проверенные факты'));
  expect((await screen.findByRole('alert')).textContent).toContain('источников не подтверждена');
  expect(screen.queryByText('Исчезло: 1; добавлено: 1.')).toBeNull();
});
it('offers a separate AI check only after confirming both exact reports',async()=>{
  const fetcher=vi.fn(async (url:string,init?:RequestInit)=>{
    if(init?.method==='POST')return Response.json({id:'job-1',status:'queued',scene_id:'s',before_revision_id:'a',after_revision_id:'b',
      is_current:true,can_reuse_checks:false,portable:false,result:null});
    return Response.json(url.endsWith('/checks')?checks:url.includes('/semantic-diff-guard?')?response()
      :url.endsWith('/semantic-fact-availability')?{available:true,reason:'Проверка доступна'}:{id:'s',revision_id:'b',text:after});
  });vi.stubGlobal('fetch',fetcher);
  show();fireEvent.click(screen.getByText('Сравнить проверенные факты'));
  expect(await screen.findByText('Исчезло: 1; добавлено: 1.')).toBeTruthy();
  fireEvent.click(screen.getByText('Проверить смысл двумя моделями'));
  fireEvent.click(await screen.findByRole('button',{name:'Запустить проверку'}));
  expect(await screen.findByText('В очереди')).toBeTruthy();
  const sent=fetcher.mock.calls.find(call=>call[1]?.method==='POST');
  expect(JSON.parse(String(sent?.[1]?.body))).toEqual({before_revision_id:'a',after_revision_id:'b',before_report_id:'one',after_report_id:'two'});
});
it('requires a passing report on both versions',async()=>{
  vi.stubGlobal('fetch',vi.fn(async ()=>Response.json([checks[0]])));
  show();fireEvent.click(screen.getByText('Сравнить проверенные факты'));
  expect((await screen.findByRole('alert')).textContent).toContain('обеих версий нужны завершённые проверки');
});
it('ignores a newer passing report for a working branch',async()=>{
  const paths:string[]=[];
  const other={...checks[1],id:'other',coverage:{kind:'final_validation',branch_id:'working-branch'}};
  vi.stubGlobal('fetch',vi.fn(async (url:string)=>{paths.push(url);return Response.json(url.endsWith('/checks')?[other,...checks]:url.includes('/semantic-diff-guard?')?response():{id:'s',revision_id:'b',text:after});}));
  show();fireEvent.click(screen.getByText('Сравнить проверенные факты'));
  expect(await screen.findByText('Исчезло: 1; добавлено: 1.')).toBeTruthy();
  expect(paths.find(x=>x.includes('/semantic-diff-guard?'))).toContain('after_report_id=two');
});
it('explains why a large change requires a full review',async()=>{
  vi.stubGlobal('fetch',vi.fn(async (url:string)=>Response.json(url.endsWith('/checks')?checks:{reason:'change_at_least_five_percent'})));
  show();fireEvent.click(screen.getByText('Сравнить проверенные факты'));
  expect((await screen.findByRole('alert')).textContent).toContain('не менее 5%');
});
it('hides results when a newer revision has been saved',async()=>{
  vi.stubGlobal('fetch',vi.fn(async (url:string)=>Response.json(url.endsWith('/checks')?checks:url.includes('/semantic-diff-guard?')?response():{id:'s',revision_id:'c',text:'другой текст'})));
  show();fireEvent.click(screen.getByText('Сравнить проверенные факты'));
  expect((await screen.findByRole('alert')).textContent).toContain('Версия сцены изменилась');
  expect(screen.queryByText('Исчезло: 1; добавлено: 1.')).toBeNull();
});
