// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest';
import {cleanup,fireEvent,render,screen,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {ReviewStageSelection} from './ReviewStageSelection';
import {setCsrf} from './api';

const options=()=>({method:'review-resume-options-v1',run_id:'old',executable_graph:false,
  options:['extractor','continuity_reviewer','style_reviewer','final_validate'].map((role,stage_index)=>({
    stage_index,role,candidate:stage_index<2,completed_result_recorded:true,reason:'Сервер проверит зависимости.'}))});
const show=()=>render(<MemoryRouter><ReviewStageSelection runId="old"/></MemoryRouter>);
const open=()=>fireEvent.click(screen.getByText('Выбрать этап продолжения'));
afterEach(()=>{cleanup();sessionStorage.clear();setCsrf('');vi.restoreAllMocks();vi.unstubAllGlobals();});

it('offers a v2 full restart and names the local preflight',async()=>{
  vi.spyOn(crypto,'randomUUID').mockReturnValue('00000000-0000-4000-8000-000000000001');
  const value={method:'review-resume-v2-options-v1',run_id:'old',executable_graph:false,
    options:[{stage_index:0,role:'scene_local_preflight',candidate:true,completed_result_recorded:true,
      reason:'Проверка начнётся заново; прежние результаты не переносятся.'},
      {stage_index:1,role:'extractor',candidate:false,completed_result_recorded:false,reason:'Не подтверждена контрольная точка.'},
      {stage_index:2,role:'continuity_reviewer',candidate:false,completed_result_recorded:false,reason:'Извлечение не подтверждено.'}]};
  const fetcher=vi.fn(async (url:string)=>Response.json(url.endsWith('/resume-options')?value:{id:'new',retry_of:'old',kind:'review'}));
  vi.stubGlobal('fetch',fetcher);show();open();
  expect(await screen.findByText('Локальная проверка текста')).toBeTruthy();
  expect(screen.getByText('Проверка начнётся заново; прежние результаты не переносятся.')).toBeTruthy();
  fireEvent.click(screen.getByRole('button',{name:'Начать с этого этапа'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  expect(fetcher.mock.calls[1][0]).toBe('/api/v1/jobs/old/resume-from/0');
});

it('resumes v2 at extraction only when its preflight checkpoint is confirmed',async()=>{
  vi.spyOn(crypto,'randomUUID').mockReturnValue('00000000-0000-4000-8000-000000000001');
  const value={method:'review-resume-v2-options-v1',run_id:'old',executable_graph:false,
    options:[{stage_index:0,role:'scene_local_preflight',candidate:true,completed_result_recorded:true,reason:'С начала'},
      {stage_index:1,role:'extractor',candidate:true,completed_result_recorded:true,reason:'Точка подтверждена'},
      {stage_index:2,role:'continuity_reviewer',candidate:false,completed_result_recorded:false,reason:'Извлечение не подтверждено.'}]};
  const fetcher=vi.fn(async (url:string)=>Response.json(url.endsWith('/resume-options')?value:{id:'new',retry_of:'old',kind:'review'}));
  vi.stubGlobal('fetch',fetcher);show();open();
  const items=await screen.findAllByRole('listitem');
  expect(within(items[1]).getByText('Извлечение фактов')).toBeTruthy();
  fireEvent.click(within(items[1]).getByRole('button',{name:'Начать с этого этапа'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  expect(fetcher.mock.calls[1][0]).toBe('/api/v1/jobs/old/resume-from/1');
});

it('offers the v2 style stage and retries an uncertain response with the same key',async()=>{
  vi.spyOn(crypto,'randomUUID').mockReturnValue('00000000-0000-4000-8000-000000000001');
  const value={method:'review-resume-v2-options-v1',run_id:'old',executable_graph:false,
    options:['scene_local_preflight','extractor','continuity_reviewer','style_reviewer'].map((role,stage_index)=>({
      stage_index,role,candidate:stage_index===3,completed_result_recorded:true,reason:'Сервер проверит зависимости.'}))};
  const keys:string[]=[];let posts=0;
  const fetcher=vi.fn(async (url:string,init?:RequestInit)=>{
    if(url.endsWith('/resume-options'))return Response.json(value);
    keys.push(new Headers(init?.headers).get('Idempotency-Key')||'');
    if(++posts===1)throw new Error('network');
    return Response.json({id:'new',retry_of:'old',kind:'review'});
  });
  vi.stubGlobal('fetch',fetcher);show();open();
  const items=await screen.findAllByRole('listitem');expect(items).toHaveLength(4);
  expect(within(items[3]).getByText('Проверка стиля')).toBeTruthy();
  fireEvent.click(within(items[3]).getByRole('button',{name:'Начать с этого этапа'}));
  fireEvent.click(await screen.findByRole('button',{name:'Проверить отправку с прежним ключом'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  expect(fetcher.mock.calls[1][0]).toBe('/api/v1/jobs/old/resume-from/3');
  expect(fetcher.mock.calls[2][0]).toBe('/api/v1/jobs/old/resume-from/3');
  expect(keys).toEqual(['00000000-0000-4000-8000-000000000001','00000000-0000-4000-8000-000000000001']);
});

it('offers final validation in v2 and recovers its saved request after reload',async()=>{
  const key='00000000-0000-4000-8000-000000000001';
  sessionStorage.setItem('bookfactory.review-stage-selection.v1:old',JSON.stringify({stage:4,key,taskId:null}));
  const value={method:'review-resume-v2-options-v1',run_id:'old',executable_graph:false,
    options:['scene_local_preflight','extractor','continuity_reviewer','style_reviewer','final_validate'].map((role,stage_index)=>(
      {stage_index,role,candidate:stage_index===4,completed_result_recorded:true,reason:'Сервер проверит зависимости.'}))};
  const fetcher=vi.fn(async (url:string,_init?:RequestInit)=>Response.json(url.endsWith('/resume-options')?value:
    {id:'new',retry_of:'old',kind:'review'}));
  vi.stubGlobal('fetch',fetcher);show();open();
  const items=await screen.findAllByRole('listitem');expect(items).toHaveLength(5);
  expect(within(items[4]).getByText('Итоговая проверка сервера')).toBeTruthy();
  fireEvent.click(within(items[4]).getByRole('button',{name:'Проверить отправку с прежним ключом'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  expect(fetcher.mock.calls[1][0]).toBe('/api/v1/jobs/old/resume-from/4');
  expect(new Headers(fetcher.mock.calls[1][1]?.headers).get('Idempotency-Key')).toBe(key);
});

it('selects only a supported stage and links the resulting task',async()=>{
  vi.spyOn(crypto,'randomUUID').mockReturnValue('00000000-0000-4000-8000-000000000001');
  const fetcher=vi.fn(async (url:string)=>Response.json(url.endsWith('/resume-options')?options():{id:'new',retry_of:'old',kind:'review'}));
  vi.stubGlobal('fetch',fetcher);show();open();
  const nodes=await screen.findAllByRole('listitem');
  expect(nodes).toHaveLength(4);
  expect(within(nodes[2]).queryByRole('button')).toBeNull();
  fireEvent.click(within(nodes[1]).getByRole('button',{name:'Начать с этого этапа'}));
  expect((await screen.findByRole('link',{name:'Открыть созданную задачу'})).getAttribute('href')).toBe('/runs?run=new#task-details');
  expect(fetcher.mock.calls[1][0]).toBe('/api/v1/jobs/old/resume-from/1');
});

it('refreshes available stages before choosing another one after a confirmed launch',async()=>{
  const firstKey='00000000-0000-4000-8000-000000000001';
  const secondKey='00000000-0000-4000-8000-000000000002';
  vi.spyOn(crypto,'randomUUID').mockReturnValueOnce(firstKey).mockReturnValueOnce(secondKey);
  let reads=0;
  const posts:Array<{url:string;key:string|null}>=[];
  vi.stubGlobal('fetch',vi.fn(async (url:string,init?:RequestInit)=>{
    if(url.endsWith('/resume-options')){
      const value=options();
      if(++reads===2) value.options[0].candidate=false;
      return Response.json(value);
    }
    posts.push({url,key:new Headers(init?.headers).get('Idempotency-Key')});
    return Response.json({id:'new-'+posts.length,retry_of:'old',kind:'review'});
  }));
  show();open();
  const firstOptions=await screen.findAllByRole('listitem');
  fireEvent.click(within(firstOptions[0]).getByRole('button',{name:'Начать с этого этапа'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  fireEvent.click(screen.getByRole('button',{name:'Выбрать другой этап'}));
  const updatedOptions=await screen.findAllByRole('listitem');
  expect(reads).toBe(2);
  expect(within(updatedOptions[0]).queryByRole('button')).toBeNull();
  fireEvent.click(within(updatedOptions[1]).getByRole('button',{name:'Начать с этого этапа'}));
  expect((await screen.findByRole('link',{name:'Открыть созданную задачу'})).getAttribute('href')).toBe('/runs?run=new-2#task-details');
  expect(posts).toEqual([
    {url:'/api/v1/jobs/old/resume-from/0',key:firstKey},
    {url:'/api/v1/jobs/old/resume-from/1',key:secondKey},
  ]);
});

it('holds other stages and retries the same key after a lost response and conflict',async()=>{
  vi.spyOn(crypto,'randomUUID').mockReturnValue('00000000-0000-4000-8000-000000000001');
  let posts=0;const keys:string[]=[];
  vi.stubGlobal('fetch',vi.fn(async (url:string,init?:RequestInit)=>{
    if(url.endsWith('/resume-options'))return Response.json(options());
    keys.push(new Headers(init?.headers).get('Idempotency-Key')||'');
    if(++posts===1)throw new Error('network');
    if(posts===2)return Response.json({detail:'Задача занята'},{status:409});
    return Response.json({id:'new',retry_of:'old',kind:'review'});
  }));
  show();open();const nodes=await screen.findAllByRole('listitem');
  fireEvent.click(within(nodes[0]).getByRole('button',{name:'Начать с этого этапа'}));
  fireEvent.click(await screen.findByRole('button',{name:'Проверить отправку с прежним ключом'}));
  expect((await screen.findByRole('alert')).textContent).toContain('Задача занята');
  expect(within(nodes[1]).queryByRole('button')).toBeNull();
  expect(screen.queryByRole('button',{name:'Выбрать другой этап'})).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'Проверить отправку с прежним ключом'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  expect(keys).toHaveLength(3);expect(new Set(keys).size).toBe(1);expect(keys[0]).toBeTruthy();
});

it.each([408,429])('keeps the original key after uncertain HTTP %s',async(status)=>{
  vi.spyOn(crypto,'randomUUID').mockReturnValue('00000000-0000-4000-8000-000000000001');
  let posts=0;const keys:string[]=[];
  vi.stubGlobal('fetch',vi.fn(async (url:string,init?:RequestInit)=>{
    if(url.endsWith('/resume-options'))return Response.json(literary());
    keys.push(new Headers(init?.headers).get('Idempotency-Key')||'');
    return ++posts===1 ? Response.json({detail:'Проверяем исход'},{status})
      : Response.json({id:'new',retry_of:'old',kind:'write'});
  }));
  show();open();const node=(await screen.findAllByRole('listitem'))[0];
  fireEvent.click(within(node).getByRole('button',{name:'Начать с этого этапа'}));
  fireEvent.click(await screen.findByRole('button',{name:'Проверить отправку с прежним ключом'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  expect(keys).toHaveLength(2);expect(keys[0]).toBeTruthy();expect(keys[1]).toBe(keys[0]);
});

it('never offers an action for malformed or untrusted options',async()=>{
  const bad=options();bad.options[1].role='other';
  vi.stubGlobal('fetch',vi.fn(async()=>Response.json(bad)));show();open();
  expect((await screen.findByRole('alert')).textContent).toContain('Не удалось проверить');
  expect(screen.queryByRole('button',{name:'Начать с этого этапа'})).toBeNull();
});

it('can resolve a saved unknown response even when the options endpoint is unavailable',async()=>{
  sessionStorage.setItem('bookfactory.review-stage-selection.v1:old',JSON.stringify({
    stage:2,key:'00000000-0000-4000-8000-000000000001',taskId:null}));
  const fetcher=vi.fn(async (url:string)=>url.endsWith('/resume-options')
    ? Response.json({detail:'unavailable'},{status:503}) : Response.json({id:'new',retry_of:'old',kind:'review'}));
  vi.stubGlobal('fetch',fetcher);show();open();
  fireEvent.click(await screen.findByRole('button',{name:'Проверить отправку с прежним ключом'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  expect(fetcher.mock.calls[1][0]).toBe('/api/v1/jobs/old/resume-from/2');
});

const literary=()=>({method:'lqe-resume-options-v1',run_id:'old',executable_graph:false,
  options:[{stage_index:5,role:'quality_verifier',candidate:true,completed_result_recorded:true,
    reason:'Предварительно: сервер проверит зависимости.'}]});

it('offers only independent LQE and uses CSRF with a write continuation',async()=>{
  setCsrf('csrf-test');
  vi.spyOn(crypto,'randomUUID').mockReturnValue('00000000-0000-4000-8000-000000000001');
  const fetcher=vi.fn(async (url:string,_init?:RequestInit)=>Response.json(url.endsWith('/resume-options')?literary():{id:'new',retry_of:'old',kind:'write'}));
  vi.stubGlobal('fetch',fetcher);show();open();
  const nodes=await screen.findAllByRole('listitem');expect(nodes).toHaveLength(1);
  expect(nodes[0].textContent).toContain('Независимая литературная проверка');
  fireEvent.click(within(nodes[0]).getByRole('button',{name:'Начать с этого этапа'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  expect(fetcher.mock.calls[1][0]).toBe('/api/v1/jobs/old/resume-from/5');
  expect(new Headers(fetcher.mock.calls[1][1]?.headers).get('X-CSRF-Token')).toBe('csrf-test');
});

it('recovers LQE with the same key even after the advisory list becomes unavailable',async()=>{
  sessionStorage.setItem('bookfactory.review-stage-selection.v1:old',JSON.stringify({
    stage:5,key:'00000000-0000-4000-8000-000000000001',taskId:null}));
  const fetcher=vi.fn(async (url:string,_init?:RequestInit)=>url.endsWith('/resume-options')
    ? Response.json({detail:'unavailable'},{status:503}) : Response.json({id:'new',retry_of:'old',kind:'write'}));
  vi.stubGlobal('fetch',fetcher);show();open();
  fireEvent.click(await screen.findByRole('button',{name:'Проверить отправку с прежним ключом'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  expect(fetcher.mock.calls[1][0]).toBe('/api/v1/jobs/old/resume-from/5');
  expect(new Headers(fetcher.mock.calls[1][1]?.headers).get('Idempotency-Key')).toBe('00000000-0000-4000-8000-000000000001');
});

it('can recover while advisory loading is still pending',async()=>{
  sessionStorage.setItem('bookfactory.review-stage-selection.v1:old',JSON.stringify({
    stage:5,key:'00000000-0000-4000-8000-000000000001',taskId:null}));
  const pending=new Promise<Response>(()=>{});
  const fetcher=vi.fn((url:string)=>url.endsWith('/resume-options') ? pending
    : Promise.resolve(Response.json({id:'new',retry_of:'old',kind:'write'})));
  vi.stubGlobal('fetch',fetcher);show();open();
  fireEvent.click(await screen.findByRole('button',{name:'Проверить отправку с прежним ключом'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
});

it('keeps recovery available when a changed advisory response omits the pending stage',async()=>{
  sessionStorage.setItem('bookfactory.review-stage-selection.v1:old',JSON.stringify({
    stage:5,key:'00000000-0000-4000-8000-000000000001',taskId:null}));
  const fetcher=vi.fn(async (url:string)=>url.endsWith('/resume-options') ? Response.json(options())
    : Response.json({id:'new',retry_of:'old',kind:'write'}));
  vi.stubGlobal('fetch',fetcher);show();open();await screen.findAllByRole('listitem');
  fireEvent.click(screen.getByRole('button',{name:'Проверить отправку с прежним ключом'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  expect(fetcher.mock.calls[1][0]).toBe('/api/v1/jobs/old/resume-from/5');
});

it('does not send an unavailable LQE stage or accept unsupported LQE stages',async()=>{
  const value=literary();value.options[0].candidate=false;
  const fetcher=vi.fn(async()=>Response.json(value));vi.stubGlobal('fetch',fetcher);show();open();
  const nodes=await screen.findAllByRole('listitem');
  expect(within(nodes[0]).queryByRole('button')).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
  cleanup();value.options[0].stage_index=4;show();open();
  expect((await screen.findByRole('alert')).textContent).toContain('Не удалось проверить');
  expect(screen.queryByRole('button',{name:'Начать с этого этапа'})).toBeNull();
});


it('resumes a written branch with the same key and branch after a timeout and reload',async()=>{
  const key='00000000-0000-4000-8000-000000000001';
  vi.spyOn(crypto,'randomUUID').mockReturnValue(key);
  const writer={method:'writer-resume-options-v1',run_id:'old',executable_graph:false,
    options:[{stage_index:1,role:'scene_local_preflight',target_kind:'write',branch_id:'branch-one',
      candidate:true,completed_result_recorded:true,reason:'Сервер проверит ветку.'}]};
  const keys:string[]=[];let posts=0;
  vi.stubGlobal('fetch',vi.fn(async (url:string,init?:RequestInit)=>{
    if(url.endsWith('/resume-options'))return Response.json(writer);
    keys.push(new Headers(init?.headers).get('Idempotency-Key')||'');
    if(++posts===1)throw new Error('timeout');
    return Response.json({id:'new',retry_of:'old',kind:'write',branch_id:'branch-one'});
  }));
  const first=show();open();
  const node=(await screen.findAllByRole('listitem'))[0];
  expect(node.textContent).toContain('Локальная проверка текста');
  fireEvent.click(within(node).getByRole('button',{name:'Начать с этого этапа'}));
  expect((await screen.findByRole('alert')).textContent).toContain('timeout');
  expect(JSON.parse(sessionStorage.getItem('bookfactory.review-stage-selection.v1:old') || '{}')).toMatchObject({kind:'write',branch:'branch-one',key});
  first.unmount();show();open();
  await screen.findByText('Сервер проверит ветку.');
  fireEvent.click(await screen.findByRole('button',{name:'Проверить отправку с прежним ключом'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  expect(keys).toEqual([key,key]);
});

it('does not trust a continuation returned for a different branch',async()=>{
  sessionStorage.setItem('bookfactory.review-stage-selection.v1:old',JSON.stringify({
    stage:1,key:'00000000-0000-4000-8000-000000000001',taskId:null,kind:'write',branch:'branch-one'}));
  vi.stubGlobal('fetch',vi.fn(async (url:string)=>url.endsWith('/resume-options')
    ? Response.json({detail:'unavailable'},{status:503})
    : Response.json({id:'new',retry_of:'old',kind:'write',branch_id:'other'})));
  show();open();
  fireEvent.click(await screen.findByRole('button',{name:'Проверить отправку с прежним ключом'}));
  expect((await screen.findByRole('alert')).textContent).toContain('Ответ запуска не подтверждён');
  expect(screen.queryByRole('link',{name:'Открыть созданную задачу'})).toBeNull();
});
