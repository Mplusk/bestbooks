// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {SemanticFactCheck} from './SemanticFactCheck';

const props={projectId:'p',sceneId:'s',beforeId:'a',afterId:'b',beforeReport:'r1',afterReport:'r2',
  beforeText:'Тим осторожно поднял письмо.',afterText:'Тим бережно поднял письмо.',disabled:false};
const json=(value:unknown,status=200)=>new Response(JSON.stringify(value),{status,headers:{'Content-Type':'application/json'}});
const availability={available:true,reason:'Проверка доступна'};
const queued={id:'job-1',status:'queued',scene_id:'s',before_revision_id:'a',after_revision_id:'b',
  is_current:true,can_reuse_checks:false,portable:false,result:null};
function completed(){
  // Fabricated HTTP fixture only: provider labels exercise UI validation and
  // are not evidence of calls to either external model.
  const first={item_hash:'hash',verdict:'SUPPORTED',before_quote:props.beforeText,after_quote:props.afterText,reason:'Действие сохранено.'};
  const second={...first,reason:'Нового события не обнаружено.'};
  const firstOutput={source_hash:'source-hash',reviewed_output_hash:null,assessments:[first]};
  const secondOutput={source_hash:'source-hash',reviewed_output_hash:'first-hash',assessments:[second]};
  return {...queued,status:'succeeded',result:{method:'semantic-fact-advisory-v1',status:'needs_review',can_reuse_checks:false,canonical:false,
    source:{before_revision_id:'a',after_revision_id:'b',before_text:props.beforeText,after_text:props.afterText,
      fact_review_source:{method:'semantic-fact-no-difference-v1',before_report_id:'r1',after_report_id:'r2',
        before_text:props.beforeText,after_text:props.afterText,items:[{item_hash:'hash',before_excerpt:props.beforeText,after_excerpt:props.afterText}]}},
    evidence:[{comparison:firstOutput,record:{status:'succeeded',transport:'provider',provider:'ollama',actual_model:'glm',output:firstOutput}},
      {comparison:secondOutput,record:{status:'succeeded',transport:'provider',provider:'deepseek',actual_model:'deepseek',output:secondOutput}}],
    assessment:{method:'semantic-fact-no-difference-v1',source_hash:'source-hash',can_reuse_checks:false,canon_changed:false,
      items:[{item_hash:'hash',agreement:'no_difference_supported_by_two_models',first,second}]}}};
}
afterEach(()=>{cleanup();sessionStorage.clear();vi.unstubAllGlobals();vi.restoreAllMocks();});

it('explains disabled availability without sending a model request',async()=>{
  const fetcher=vi.fn(async()=>json({available:false,reason:'Проверка отключена'}));vi.stubGlobal('fetch',fetcher);
  render(<SemanticFactCheck {...props}/>);fireEvent.click(screen.getByText('Проверить смысл двумя моделями'));
  expect(await screen.findByText('Проверка отключена')).toBeTruthy();
  expect(screen.queryByRole('button',{name:'Запустить проверку'})).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it('submits the exact two reports once with an idempotency key',async()=>{
  const fetcher=vi.fn(async (_url:string,init?:RequestInit)=>json(init?.method==='POST'?queued:availability));vi.stubGlobal('fetch',fetcher);
  render(<SemanticFactCheck {...props}/>);fireEvent.click(screen.getByText('Проверить смысл двумя моделями'));
  fireEvent.click(await screen.findByRole('button',{name:'Запустить проверку'}));
  expect(await screen.findByText('В очереди')).toBeTruthy();
  const init=fetcher.mock.calls[1][1];expect(JSON.parse(String(init?.body))).toEqual({before_revision_id:'a',after_revision_id:'b',before_report_id:'r1',after_report_id:'r2'});
  expect(new Headers(init?.headers).get('Idempotency-Key')).toMatch(/^[a-f0-9-]{36}$/i);
});

it('shows only evidence from two distinct providers and matching quotations',async()=>{
  const fetcher=vi.fn(async (_url:string,init?:RequestInit)=>json(init?.method==='POST'?completed():availability));vi.stubGlobal('fetch',fetcher);
  render(<SemanticFactCheck {...props}/>);fireEvent.click(screen.getByText('Проверить смысл двумя моделями'));
  fireEvent.click(await screen.findByRole('button',{name:'Запустить проверку'}));
  expect(await screen.findByText('Обе модели подтвердили оценку')).toBeTruthy();
  expect(screen.getByText(/ollama · glm \/ deepseek · deepseek/)).toBeTruthy();
  expect(screen.getAllByText(props.beforeText)).toHaveLength(2);
});

it('does not present a test response or altered assessment as a real review',async()=>{
  const response=completed();response.result.evidence[0].record.transport='test';
  const fetcher=vi.fn(async (_url:string,init?:RequestInit)=>json(init?.method==='POST'?response:availability));vi.stubGlobal('fetch',fetcher);
  render(<SemanticFactCheck {...props}/>);fireEvent.click(screen.getByText('Проверить смысл двумя моделями'));
  fireEvent.click(await screen.findByRole('button',{name:'Запустить проверку'}));
  expect((await screen.findByRole('alert')).textContent).toContain('Не удалось подтвердить');
  expect(screen.queryByText('Обе модели подтвердили оценку')).toBeNull();
});

it('rejects assessment text that differs from the stored model response',async()=>{
  const response=completed();
  response.result.assessment.items[0].first={...response.result.assessment.items[0].first,reason:'Подменённое объяснение'};
  const fetcher=vi.fn(async (_url:string,init?:RequestInit)=>json(init?.method==='POST'?response:availability));vi.stubGlobal('fetch',fetcher);
  render(<SemanticFactCheck {...props}/>);fireEvent.click(screen.getByText('Проверить смысл двумя моделями'));
  fireEvent.click(await screen.findByRole('button',{name:'Запустить проверку'}));
  expect((await screen.findByRole('alert')).textContent).toContain('Не удалось подтвердить');
  expect(screen.queryByText('Подменённое объяснение')).toBeNull();
});

it('hides an old result when the displayed text changes',async()=>{
  const fetcher=vi.fn(async (_url:string,init?:RequestInit)=>json(init?.method==='POST'?completed():availability));vi.stubGlobal('fetch',fetcher);
  const view=render(<SemanticFactCheck {...props}/>);fireEvent.click(screen.getByText('Проверить смысл двумя моделями'));
  fireEvent.click(await screen.findByRole('button',{name:'Запустить проверку'}));
  expect(await screen.findByText('Обе модели подтвердили оценку')).toBeTruthy();
  view.rerender(<SemanticFactCheck {...props} afterText="Другая версия текста."/>);
  await waitFor(()=>expect(screen.queryByText('Обе модели подтвердили оценку')).toBeNull());
});

it('retries an uncertain delivery using the same key',async()=>{
  let posts=0;const fetcher=vi.fn(async (_url:string,init?:RequestInit)=>{
    if(init?.method!=='POST')return json(availability);if(++posts===1)throw new Error('lost');return json(queued);
  });vi.stubGlobal('fetch',fetcher);
  render(<SemanticFactCheck {...props}/>);fireEvent.click(screen.getByText('Проверить смысл двумя моделями'));
  fireEvent.click(await screen.findByRole('button',{name:'Запустить проверку'}));
  fireEvent.click(await screen.findByRole('button',{name:'Проверить прежнюю отправку'}));
  await waitFor(()=>expect(screen.getByText('В очереди')).toBeTruthy());
  const calls=fetcher.mock.calls.filter(call=>call[1]?.method==='POST');
  expect(new Headers(calls[0][1]?.headers).get('Idempotency-Key')).toBe(new Headers(calls[1][1]?.headers).get('Idempotency-Key'));
});
