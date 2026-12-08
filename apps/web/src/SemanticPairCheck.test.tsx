// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest';
import {cleanup,fireEvent,render,screen} from '@testing-library/react';
import {SemanticPairCheck,orientQuotes} from './SemanticPairCheck';

const props={projectId:'p',sceneId:'s',beforeId:'a',afterId:'b',beforeText:'Было.',afterText:'Стало.',disabled:false};
const response={id:'task-id',scene_id:'s',before_revision_id:'a',after_revision_id:'b',status:'unknown_remote_outcome',
  is_current:true,can_reuse_checks:false,portable:false,attempts:[],result:null,candidate_label:'B',orientation_source:'random'};
afterEach(()=>{cleanup();sessionStorage.clear();vi.restoreAllMocks();vi.unstubAllGlobals();});

it('maps blind comparison quotations to the correct revisions in both orientations',()=>{
  expect(orientQuotes('A','новый фрагмент','старый фрагмент')).toEqual({before_quote:'старый фрагмент',after_quote:'новый фрагмент'});
  expect(orientQuotes('B','старый фрагмент','новый фрагмент')).toEqual({before_quote:'старый фрагмент',after_quote:'новый фрагмент'});
});

it('rejects a conflicting historical orientation',async()=>{
  vi.stubGlobal('fetch',vi.fn(async ()=>Response.json({...response,candidate_label:'A',orientation_source:'legacy_fixed'})));
  render(<SemanticPairCheck {...props}/>);fireEvent.click(screen.getByText('Запустить сверку двух версий'));
  expect(await screen.findByRole('alert')).toBeTruthy();
  expect(screen.queryByText('Исход запроса неизвестен')).toBeNull();
});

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

it('explains a failed reservation without offering another send',async()=>{
  const error='Не удалось сохранить первую попытку сверки. Запрос модели не отправлен.';
  const fetcher=vi.fn(async ()=>Response.json({...response,status:'failed',error}));
  vi.stubGlobal('fetch',fetcher);
  render(<SemanticPairCheck {...props}/>);
  fireEvent.click(screen.getByText('Запустить сверку двух версий'));
  expect(await screen.findByText(error)).toBeTruthy();
  expect(screen.queryByRole('button')).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it('shows unresolved dimensions and both models for a completed advisory comparison',async()=>{
  const reason='Есть сомнения (авторский замысел).';
  const dimensions=['meaning','plot_facts','author_style','emotion','characters','causality','literary_devices',
    'spelling','contradictions','audience','author_intent','significant_losses'];
  const evidence=['deepseek-v4-pro','glm-5.3'].map((actual_model,index)=>({
    record:{status:'succeeded',transport:'provider',provider:'ollama',actual_model,output:{
      dimensions:dimensions.map(dimension=>({dimension,quote_a:props.beforeText,quote_b:props.afterText,
        stronger:index===0 && dimension==='author_intent' ? 'uncertain' : 'equal',explanation:'Вывод по цитатам.'})),
    }},
    comparison:{status:index===0 ? 'INCONCLUSIVE' : 'PASS',reasons:index===0 ? [reason] : []},
  }));
  vi.stubGlobal('fetch',vi.fn(async ()=>Response.json({...response,status:'succeeded',attempts:[{},{}],
    result:{method:'semantic-pair-advisory-v1',status:'needs_review',can_reuse_checks:false,canonical:false,evidence,
      source:{before_revision_id:props.beforeId,after_revision_id:props.afterId,before_text:props.beforeText,
        after_text:props.afterText,blind_label:'B'}},
  })));
  render(<SemanticPairCheck {...props}/>);
  fireEvent.click(screen.getByText('Запустить сверку двух версий'));
  expect(await screen.findByText('Остались вопросы по критериям «Авторский замысел».')).toBeTruthy();
  expect(screen.getByText('ollama · deepseek-v4-pro')).toBeTruthy();
  expect(screen.getByText('ollama · glm-5.3')).toBeTruthy();
  expect(screen.getByText(reason)).toBeTruthy();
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

it.each([
  {status:'stale',is_current:false,state:'received_stale',message:'Контекст или версия изменились'},
  {status:'unknown_remote_outcome',is_current:true,state:'received_late',message:'Исход запроса неизвестен'},
])('does not show unverified $state as a current result',async ({status,is_current,state,message})=>{
  vi.stubGlobal('fetch',vi.fn(async ()=>Response.json({...response,status,is_current,
    attempts:[{state,record:{output:{unverified:'Не показывать как результат'}}}]})));
  render(<SemanticPairCheck {...props}/>);fireEvent.click(screen.getByText('Запустить сверку двух версий'));
  expect(await screen.findByText(new RegExp(message))).toBeTruthy();
  expect(screen.queryByText('Не показывать как результат')).toBeNull();
});
