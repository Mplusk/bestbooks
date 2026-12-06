// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {ReviewCheckpointResume} from './ReviewCheckpointResume';

const available=()=>({method:'review-stage-checkpoint-v1',run_id:'old',resume_enabled:true,checkpoints:[{stage_index:1,
  role:'continuity_reviewer',transport:'provider',resume_candidate:true,reusable:null,reuse_requires_preflight:true,reuse_reason:'Доступен запрос'}]});
function show(){return render(<MemoryRouter><ReviewCheckpointResume runId="old"/></MemoryRouter>);}
function open(){fireEvent.click(screen.getByText('Контрольные точки проверки'));}
afterEach(()=>{cleanup();sessionStorage.clear();vi.restoreAllMocks();vi.unstubAllGlobals();});
it('creates one guarded review and links the returned task',async()=>{
  vi.spyOn(crypto,'randomUUID').mockReturnValue('00000000-0000-4000-8000-000000000001');
  const fetcher=vi.fn(async (url:string, init?:RequestInit)=>{void init;return Response.json(url.endsWith('/stage-checkpoints')?available():
    {id:'new',retry_of:'old',kind:'review'});});
  vi.stubGlobal('fetch',fetcher);show();open();fireEvent.click(await screen.findByRole('button',{name:'Продолжить проверку'}));
  expect((await screen.findByRole('link',{name:'Открыть созданную задачу'})).getAttribute('href')).toBe('/runs?run=new#task-details');
  const [,init]=fetcher.mock.calls[1];expect(new Headers(init?.headers).get('Idempotency-Key')).toBe('00000000-0000-4000-8000-000000000001');
  expect(fetcher.mock.calls[1][0]).toContain('/resume-review-from/1');
});
it('keeps the original idempotency key after a lost response',async()=>{
  vi.spyOn(crypto,'randomUUID').mockReturnValue('00000000-0000-4000-8000-000000000001');
  let posts=0; const keys:string[]=[];
  vi.stubGlobal('fetch',vi.fn(async (url:string,init?:RequestInit)=>{
    if(url.endsWith('/stage-checkpoints'))return Response.json(available());
    keys.push(new Headers(init?.headers).get('Idempotency-Key')||'');if(++posts===1)throw new Error('network');
    return Response.json({id:'new',retry_of:'old',kind:'review'});
  }));
  show();open();fireEvent.click(await screen.findByRole('button',{name:'Продолжить проверку'}));
  fireEvent.click(await screen.findByRole('button',{name:'Проверить отправку с прежним ключом'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});expect(keys).toEqual([keys[0],keys[0]]);expect(keys[0]).toBeTruthy();
});
it('retains the unknown outcome after a subsequent conflict',async()=>{
  vi.spyOn(crypto,'randomUUID').mockReturnValue('00000000-0000-4000-8000-000000000001');
  let posts=0; const keys:string[]=[];
  vi.stubGlobal('fetch',vi.fn(async (url:string,init?:RequestInit)=>{
    if(url.endsWith('/stage-checkpoints'))return Response.json(available());
    keys.push(new Headers(init?.headers).get('Idempotency-Key')||'');
    if(++posts===1)throw new Error('network');
    if(posts===2)return Response.json({detail:'Задача изменяется'},{status:409});
    return Response.json({id:'new',retry_of:'old',kind:'review'});
  }));
  show();open();fireEvent.click(await screen.findByRole('button',{name:'Продолжить проверку'}));
  fireEvent.click(await screen.findByRole('button',{name:'Проверить отправку с прежним ключом'}));
  expect((await screen.findByRole('alert')).textContent).toContain('Задача изменяется');
  expect(screen.getByText(/Если первая отправка не дошла/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button',{name:'Проверить отправку с прежним ключом'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});expect(new Set(keys).size).toBe(1);
});
it('allows recovery with the saved key when the checkpoint is no longer available',async()=>{
  sessionStorage.setItem('bookfactory.review-resume.v1:old',JSON.stringify({key:'00000000-0000-4000-8000-000000000001',taskId:null}));
  const unavailable=available();unavailable.resume_enabled=false;unavailable.checkpoints[0].resume_candidate=false;
  unavailable.checkpoints[0].reuse_requires_preflight=false;unavailable.checkpoints[0].reuse_reason='Режим выключен';
  const fetcher=vi.fn(async (url:string, init?:RequestInit)=>{void init;return Response.json(url.endsWith('/stage-checkpoints')?unavailable:{id:'new',retry_of:'old',kind:'review'});});
  vi.stubGlobal('fetch',fetcher);show();open();
  fireEvent.click(await screen.findByRole('button',{name:'Проверить отправку с прежним ключом'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  const [,init]=fetcher.mock.calls.find(([url])=>url.includes('/resume-review-from/'))!;
  expect(new Headers(init?.headers).get('Idempotency-Key')).toBe('00000000-0000-4000-8000-000000000001');
});
it('never offers an action for a disabled or unsupported checkpoint',async()=>{
  const value=available();value.resume_enabled=false;value.checkpoints[0].resume_candidate=false;
  value.checkpoints[0].reusable=null;value.checkpoints[0].reuse_requires_preflight=false;value.checkpoints[0].reuse_reason='Режим выключен';
  vi.stubGlobal('fetch',vi.fn(async ()=>Response.json(value)));show();open();await waitFor(()=>expect(screen.getByText('Режим выключен')).toBeTruthy());
  expect(screen.queryByRole('button',{name:'Продолжить проверку'})).toBeNull();
});
it('does not present a test response as a real resumable checkpoint',async()=>{
  const value=available();value.checkpoints[0].transport='test';
  vi.stubGlobal('fetch',vi.fn(async ()=>Response.json(value)));show();open();
  expect(await screen.findByText(/Это тестовый ответ/)).toBeTruthy();
  expect(screen.queryByRole('button',{name:'Продолжить проверку'})).toBeNull();
});
it('rejects a response pointing to an unrelated run',async()=>{
  vi.spyOn(crypto,'randomUUID').mockReturnValue('00000000-0000-4000-8000-000000000001');
  vi.stubGlobal('fetch',vi.fn(async (url:string)=>Response.json(url.endsWith('/stage-checkpoints')?available():{id:'new',retry_of:'other',kind:'review'})));
  show();open();fireEvent.click(await screen.findByRole('button',{name:'Продолжить проверку'}));
  expect((await screen.findByRole('alert')).textContent).toContain('не подтверждён');
  expect(screen.queryByRole('link',{name:'Открыть созданную задачу'})).toBeNull();
});
it('resumes the style checkpoint with its own stage and idempotency key',async()=>{
  vi.spyOn(crypto,'randomUUID').mockReturnValue('00000000-0000-4000-8000-000000000002');
  const value={...available(),style_resume_enabled:true,checkpoints:[{...available().checkpoints[0],stage_index:2,role:'style_reviewer'}]};
  const fetcher=vi.fn(async (url:string, init?:RequestInit)=>{void init;return Response.json(url.endsWith('/stage-checkpoints')?value:{id:'style-new',retry_of:'old',kind:'review'});});
  vi.stubGlobal('fetch',fetcher);render(<MemoryRouter><ReviewCheckpointResume runId="old" stage={2}/></MemoryRouter>);
  fireEvent.click(screen.getByText('Контрольная точка стиля'));
  fireEvent.click(await screen.findByRole('button',{name:'Продолжить после проверки стиля'}));
  await screen.findByRole('link',{name:'Открыть созданную задачу'});
  expect(fetcher.mock.calls[1][0]).toContain('/resume-review-from/2');
  expect(sessionStorage.getItem('bookfactory.review-resume.v1:old:style')).toContain('style-new');
});
it('rejects style availability without the base review checkpoint mode',async()=>{
  const value={...available(),resume_enabled:false,style_resume_enabled:true,checkpoints:[{...available().checkpoints[0],stage_index:2,role:'style_reviewer'}]};
  vi.stubGlobal('fetch',vi.fn(async ()=>Response.json(value)));
  render(<MemoryRouter><ReviewCheckpointResume runId="old" stage={2}/></MemoryRouter>);
  fireEvent.click(screen.getByText('Контрольная точка стиля'));
  expect((await screen.findByRole('alert')).textContent).toContain('Не удалось загрузить');
  expect(screen.queryByRole('button',{name:'Продолжить после проверки стиля'})).toBeNull();
});
