// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest';
import {cleanup,fireEvent,render,screen,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {ReviewStageSelection} from './ReviewStageSelection';

const options=()=>({method:'review-resume-options-v1',run_id:'old',executable_graph:false,
  options:['extractor','continuity_reviewer','style_reviewer','final_validate'].map((role,stage_index)=>({
    stage_index,role,candidate:stage_index<2,completed_result_recorded:true,reason:'Сервер проверит зависимости.'}))});
const show=()=>render(<MemoryRouter><ReviewStageSelection runId="old"/></MemoryRouter>);
const open=()=>fireEvent.click(screen.getByText('Выбрать этап завершённой проверки'));
afterEach(()=>{cleanup();sessionStorage.clear();vi.restoreAllMocks();vi.unstubAllGlobals();});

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
  fireEvent.click(screen.getByRole('button',{name:'Проверить отправку с прежним ключом'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  expect(keys).toHaveLength(3);expect(new Set(keys).size).toBe(1);expect(keys[0]).toBeTruthy();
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
