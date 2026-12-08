// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest';
import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {BatchWriterRecovery} from './BatchWriterRecovery';

const json=(value:unknown,status=200)=>new Response(JSON.stringify(value),{status,headers:{'Content-Type':'application/json'}});
afterEach(()=>{cleanup();vi.unstubAllGlobals();});

it('does not offer recovery for unrelated tasks',async()=>{
  vi.stubGlobal('fetch',vi.fn(async()=>json({available:false})));
  render(<BatchWriterRecovery runId="r"/>);
  await waitFor(()=>expect(fetch).toHaveBeenCalledOnce());
  expect(screen.queryByRole('button',{name:'Подтвердить остановку'})).toBeNull();
});

it('requires explicit operator verification and never retries the request',async()=>{
  const fetcher=vi.fn(async(_url:string,init?:RequestInit)=>init?.method==='POST'
    ? json({fence_id:'f',release_id:'a',status:'unknown_remote_outcome',retried:false})
    : json({available:true,fence_id:'f',attested:false}));
  vi.stubGlobal('fetch',fetcher);
  render(<BatchWriterRecovery runId="r/1"/>);
  const button=await screen.findByRole('button',{name:'Подтвердить остановку'}) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  fireEvent.click(screen.getByRole('checkbox'));
  fireEvent.change(screen.getByLabelText('Как проверена остановка'),{target:{value:'Остановлены все старые процессы и проверено отсутствие исполнителей.'}});
  expect(button.disabled).toBe(false);fireEvent.click(button);
  expect((await screen.findByRole('status')).textContent).toContain('Результат запроса по-прежнему неизвестен');
  expect(fetcher.mock.calls.map(call=>call[0])).toEqual(['/api/v1/jobs/r%2F1/batch-writer-recovery','/api/v1/jobs/r%2F1/batch-writer-recovery']);
  expect(JSON.parse(String(fetcher.mock.calls[1][1]?.body))).toEqual({fence_id:'f',confirmed_stopped:true,
    attestation:'Остановлены все старые процессы и проверено отсутствие исполнителей.'});
});

it('offers specialist recovery only for a matching unknown fence and keeps the outcome unknown',async()=>{
  const fetcher=vi.fn(async(_url:string,init?:RequestInit)=>init?.method==='POST'
    ? json({fence_id:'s',release_id:'a',status:'unknown_remote_outcome',retried:false})
    : json({available:true,fence_id:'s',attested:false}));
  vi.stubGlobal('fetch',fetcher);
  render(<BatchWriterRecovery runId="r/1" kind="specialist"/>);
  const button=await screen.findByRole('button',{name:'Подтвердить остановку'}) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  expect(fetcher).toHaveBeenCalledTimes(1);
  expect(screen.getByText(/блокировку данных и настроек/)).toBeTruthy();
  fireEvent.click(screen.getByRole('checkbox'));
  fireEvent.change(screen.getByLabelText('Как проверена остановка'),{target:{value:'Остановлены все старые процессы и проверено отсутствие исполнителей.'}});
  fireEvent.click(button);
  expect((await screen.findByRole('status')).textContent).toContain('Результат запроса по-прежнему неизвестен');
  expect(fetcher.mock.calls.map(call=>call[0])).toEqual(['/api/v1/jobs/r%2F1/specialist-source-recovery','/api/v1/jobs/r%2F1/specialist-source-recovery']);
  expect(JSON.parse(String(fetcher.mock.calls[1][1]?.body))).toEqual({fence_id:'s',confirmed_stopped:true,
    attestation:'Остановлены все старые процессы и проверено отсутствие исполнителей.'});
});

it('does not offer specialist release for unavailable or malformed recovery',async()=>{
  vi.stubGlobal('fetch',vi.fn(async()=>json({available:false})));
  const view=render(<BatchWriterRecovery runId="r" kind="specialist"/>);
  await waitFor(()=>expect(fetch).toHaveBeenCalledOnce());
  expect(screen.queryByRole('button',{name:'Подтвердить остановку'})).toBeNull();
  view.unmount();vi.unstubAllGlobals();
  vi.stubGlobal('fetch',vi.fn(async()=>json({available:true,fence_id:'s'})));
  render(<BatchWriterRecovery runId="r" kind="specialist"/>);
  expect(await screen.findByRole('alert')).toBeTruthy();
  expect(screen.queryByRole('button',{name:'Подтвердить остановку'})).toBeNull();
});

it('does not ask for specialist attestation twice',async()=>{
  vi.stubGlobal('fetch',vi.fn(async()=>json({available:true,fence_id:'s',attested:true})));
  render(<BatchWriterRecovery runId="r" kind="specialist"/>);
  expect((await screen.findByRole('status')).textContent).toContain('по-прежнему неизвестен');
  expect(screen.queryByRole('button',{name:'Подтвердить остановку'})).toBeNull();
  expect(fetch).toHaveBeenCalledTimes(1);
});
