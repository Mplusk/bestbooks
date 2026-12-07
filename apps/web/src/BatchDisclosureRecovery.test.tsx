// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest';
import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {BatchDisclosureRecovery} from './BatchDisclosureRecovery';

const json=(value:unknown,status=200)=>new Response(JSON.stringify(value),{status,headers:{'Content-Type':'application/json'}});
afterEach(()=>{cleanup();vi.unstubAllGlobals();});

it('does not offer recovery for unrelated tasks',async()=>{
  vi.stubGlobal('fetch',vi.fn(async()=>json({available:false})));
  render(<BatchDisclosureRecovery runId="r"/>);
  await waitFor(()=>expect(fetch).toHaveBeenCalledOnce());
  expect(screen.queryByRole('button',{name:'Подтвердить остановку'})).toBeNull();
});

it('requires explicit operator verification and never retries the request',async()=>{
  const fetcher=vi.fn(async(_url:string,init?:RequestInit)=>init?.method==='POST'
    ? json({task_id:'t',release_id:'a',status:'unknown_remote_outcome',retried:false})
    : json({available:true,task_id:'t',attested:false}));
  vi.stubGlobal('fetch',fetcher);
  render(<BatchDisclosureRecovery runId="r/1"/>);
  const button=await screen.findByRole('button',{name:'Подтвердить остановку'}) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  fireEvent.click(screen.getByRole('checkbox'));
  fireEvent.change(screen.getByLabelText('Как проверена остановка'),{target:{value:'Остановлены все старые процессы и проверено отсутствие исполнителей.'}});
  expect(button.disabled).toBe(false);fireEvent.click(button);
  expect((await screen.findByRole('status')).textContent).toContain('Результат проверки по-прежнему неизвестен');
  expect(fetcher.mock.calls.map(call=>call[0])).toEqual(['/api/v1/jobs/r%2F1/batch-disclosure-recovery','/api/v1/jobs/r%2F1/batch-disclosure-recovery']);
  expect(JSON.parse(String(fetcher.mock.calls[1][1]?.body))).toEqual({task_id:'t',confirmed_stopped:true,
    attestation:'Остановлены все старые процессы и проверено отсутствие исполнителей.'});
});
