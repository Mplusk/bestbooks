// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest';
import {cleanup,fireEvent,render,screen} from '@testing-library/react';
import {SemanticPairCheck} from './SemanticPairCheck';

const props={projectId:'p',sceneId:'s',beforeId:'a',afterId:'b',beforeText:'Было.',afterText:'Стало.',disabled:false};
const response={id:'task-id',scene_id:'s',before_revision_id:'a',after_revision_id:'b',status:'unknown_remote_outcome',
  is_current:true,can_reuse_checks:false,portable:false,attempts:[],result:null};
afterEach(()=>{cleanup();sessionStorage.clear();vi.restoreAllMocks();vi.unstubAllGlobals();});

it('reuses the persisted key after a lost response and reload',async()=>{
  const keys:string[]=[]; let first=true;
  vi.stubGlobal('fetch',vi.fn(async (_url:string,init:RequestInit)=>{
    keys.push(new Headers(init.headers).get('Idempotency-Key')||'');
    if(first){first=false;throw new Error('lost response');} return Response.json(response);
  }));
  const view=render(<SemanticPairCheck {...props}/>);
  fireEvent.click(screen.getByText('Запустить сверку двух версий'));
  expect(await screen.findByText(/Не удалось подтвердить отправку/)).toBeTruthy();
  view.unmount();render(<SemanticPairCheck {...props}/>);
  fireEvent.click(screen.getByText('Проверить отправку по прежнему ключу'));
  expect(await screen.findByText('Исход запроса неизвестен')).toBeTruthy();
  expect(keys.length).toBe(2); expect(keys[0]).toBeTruthy(); expect(keys[1]).toBe(keys[0]);
});

it('remembers the task after reload and only reads its state',async()=>{
  const methods:string[]=[];
  vi.stubGlobal('fetch',vi.fn(async (_url:string,init:RequestInit)=>{methods.push(init.method||'GET');return Response.json(response);}));
  const view=render(<SemanticPairCheck {...props}/>);
  fireEvent.click(screen.getByText('Запустить сверку двух версий'));
  expect(await screen.findByText('Исход запроса неизвестен')).toBeTruthy();
  view.unmount();render(<SemanticPairCheck {...props}/>);
  fireEvent.click(screen.getByText('Проверить состояние задачи'));
  expect(await screen.findByText('Исход запроса неизвестен')).toBeTruthy();
  expect(methods).toEqual(['POST','GET']);
});

it('never sends a paid request when key storage fails',async()=>{
  const fetcher=vi.fn();vi.stubGlobal('fetch',fetcher);
  vi.spyOn(Storage.prototype,'setItem').mockImplementation(()=>{throw new Error('storage denied');});
  render(<SemanticPairCheck {...props}/>);fireEvent.click(screen.getByText('Запустить сверку двух версий'));
  expect(await screen.findByRole('alert')).toBeTruthy();
  expect(fetcher).not.toHaveBeenCalled();
  expect((screen.getByRole('button') as HTMLButtonElement).disabled).toBe(true);
});

it('keeps the previous key when editing temporarily disables comparison',async()=>{
  const keys:string[]=[];vi.stubGlobal('fetch',vi.fn(async (_url:string,init:RequestInit)=>{
    keys.push(new Headers(init.headers).get('Idempotency-Key')||'');throw new Error('lost response');}));
  const view=render(<SemanticPairCheck {...props}/>);fireEvent.click(screen.getByText('Запустить сверку двух версий'));
  expect(await screen.findByRole('alert')).toBeTruthy();
  view.rerender(<SemanticPairCheck {...props} disabled/>);view.rerender(<SemanticPairCheck {...props}/>);
  fireEvent.click(screen.getByText('Проверить отправку по прежнему ключу'));
  expect(keys.length).toBe(2);expect(keys[1]).toBe(keys[0]);
});
