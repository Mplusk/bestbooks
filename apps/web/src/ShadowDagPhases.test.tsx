// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest';
import {cleanup,fireEvent,render,screen} from '@testing-library/react';
import {QueryClient,QueryClientProvider} from '@tanstack/react-query';
import {MemoryRouter} from 'react-router-dom';
import {ShadowDagPhases} from './ShadowDagPhases';
import {TaskStageGraph} from './TaskStageGraph';

const phases=['draft','deterministic','facts','canon','style','edit','final'];
const node=(id:string,phase:string|null,state:string,count:number,output:string|null=null)=>({id,phase,state,record_count:count,
  output_hash:output,iteration:null,iteration_origin:'unknown',manifest_complete:false,reusable:false,input_manifest_hash:'a'.repeat(64)});
const response=(run='r')=>({contract_version:'bookfactory-shadow-dag-v1',run_id:run,sequence_source:'recorded',
  scheduler:false,reuse_allowed:false,future_branches_known:false,projection_hash:'a'.repeat(64),
  phases:phases.map(id=>({id})),nodes:[node('one','draft','recorded',1),node('two','facts','unknown',1)],
  edges:[{source:'one',target:'two',kind:'recorded_sequence'}]});
const show=(id='r')=>{const client=new QueryClient({defaultOptions:{queries:{retry:false}}});
  return {client,...render(<QueryClientProvider client={client}><MemoryRouter><ShadowDagPhases runId={id}/></MemoryRouter></QueryClientProvider>)};};
afterEach(()=>{cleanup();vi.unstubAllGlobals();});

it('shows all seven phases without declaring missing records or a scheduler complete',async()=>{
  vi.stubGlobal('fetch',vi.fn(async()=>Response.json(response())));show();
  expect(await screen.findByText('Черновик')).toBeTruthy();
  expect(screen.getByText('Локальные проверки')).toBeTruthy();
  expect(screen.getAllByText(/Нет записи; состояние неизвестно/)).toHaveLength(5);
  expect(screen.getByText(/Есть запись · ответ не сохранён/)).toBeTruthy();
  expect(screen.getByText(/Состояние неизвестно · итерация неизвестна/)).toBeTruthy();
  expect(screen.getByText(/не исполнитель конвейера/)).toBeTruthy();
});

it.each(['cycle','dangling','malformed'])('rejects %s graph without displaying claims',async bad=>{
  const value=response();
  if(bad==='cycle') value.edges.push({source:'two',target:'one',kind:'recorded_sequence'});
  if(bad==='dangling') value.edges.push({source:'two',target:'missing',kind:'recorded_after'});
  if(bad==='malformed') value.nodes[0].record_count=0;
  vi.stubGlobal('fetch',vi.fn(async()=>Response.json(value)));show();
  expect((await screen.findByRole('alert')).textContent).toContain('неполный или повреждён');
  expect(screen.queryByText('Черновик')).toBeNull();
});

it('hides previous snapshot after refresh failure',async()=>{
  vi.stubGlobal('fetch',vi.fn().mockResolvedValueOnce(Response.json(response())).mockResolvedValueOnce(new Response('{}',{status:500})));
  const view=show();expect(await screen.findByText('Черновик')).toBeTruthy();
  await view.client.refetchQueries({queryKey:['shadow-dag','r']});
  expect(await screen.findByRole('alert')).toBeTruthy();expect(screen.queryByText('Черновик')).toBeNull();
});

it('does not request the shadow graph until the owner opens it',async()=>{
  const calls:string[]=[];
  vi.stubGlobal('fetch',vi.fn(async (url:string)=>{calls.push(url);
    return Response.json(url.endsWith('/shadow-dag') ? response() : {run_id:'r',run_status:'queued',sequence_source:'recorded',
      current_index:null,stage_count:0,unindexed_record_count:0,limitations:[],stages:[]});}));
  const client=new QueryClient({defaultOptions:{queries:{retry:false}}});
  render(<QueryClientProvider client={client}><MemoryRouter><TaskStageGraph runId="r"/></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText('Последовательность не сохранена или не распознана.')).toBeTruthy();
  expect(calls).toEqual(['/api/v1/jobs/r/stage-graph']);
  fireEvent.click(screen.getByText('Посмотреть семь фаз'));
  expect(await screen.findByText('Черновик')).toBeTruthy();
  expect(calls).toEqual(['/api/v1/jobs/r/stage-graph','/api/v1/jobs/r/shadow-dag']);
});
