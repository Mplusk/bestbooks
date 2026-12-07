// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AnchorDisclosure } from './AnchorDisclosure';
import { api, ApiError } from './api';

vi.mock('./api', async original => ({ ...(await original<typeof import('./api')>()), api: vi.fn() }));
const anchor = { anchor_id: 'a', anchor_version: 2, fingerprint: 'f'.repeat(64), quote: 'Тим взял письмо.',
  redacted_fields: ['value'], transmitted_fields: { subject: 'конверт', predicate: 'holder', value: 'Тим' } };
const preview = { revision_id: 'rev', canon_head_id: 'head', anchors: [anchor], model_problem: null,
  models: [{ connection_id:'c1', connection_name:'Giga', family:'chatCompletions', provider: 'gigachat', model: 'giga' },
    { connection_id:'c2', connection_name:'Deep', family:'chatCompletions', provider: 'deepseek', model: 'ds' }] };
const task = { id: 'task', anchor_id: 'a', revision_id: 'rev', status: 'succeeded', phase: 'second', operator: 'owner',
  approval: 'declared_unverified', error: null,
  first_result: {provider: 'gigachat', actual_model: 'giga-actual', output: {status: 'PASS', reason: 'Есть цитата'}},
  second_result: {provider: 'deepseek', actual_model: 'ds-actual', output: {status: 'FAIL', reason: 'Недостаточно данных'}} };
beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal('crypto', { randomUUID: () => 'fixed-key', subtle: { digest: async (_algorithm: string, input: BufferSource) => {
    const bytes = new Uint8Array(input as ArrayBuffer); let value = 0;
    bytes.forEach(byte => { value = (value * 31 + byte) >>> 0; });
    return new Uint32Array([value]).buffer;
  } } });
});
afterEach(() => { cleanup(); vi.resetAllMocks(); vi.unstubAllGlobals(); });
function show() { const client = new QueryClient({defaultOptions:{queries:{retry:false}}});
  render(<QueryClientProvider client={client}><AnchorDisclosure project="p" scene="s" /></QueryClientProvider>);
  fireEvent.click(screen.getByText('Сверить скрытые поля фактов сцены'));
  return client;
}
async function chooseAnchor() {
  const select = await screen.findByLabelText('Выберите факт текущей сцены');
  fireEvent.change(select, {target:{value:'a'}});
  await screen.findByText('Факт сцены · версия привязки 2');
}
function ready() {
  fireEvent.click(screen.getByLabelText('Значение'));
  fireEvent.change(screen.getByLabelText('Кто принимает решение'), {target:{value:'owner'}});
  fireEvent.change(screen.getByLabelText('Первая модель'), {target:{value:JSON.stringify(['c1','giga','chatCompletions'])}});
  fireEvent.change(screen.getByLabelText('Вторая модель'), {target:{value:JSON.stringify(['c2','ds','chatCompletions'])}});
  fireEvent.change(screen.getByLabelText('Дословные цитаты текущей сцены, по одной в строке'), {target:{value:'Тим взял письмо.'}});
  fireEvent.change(screen.getByLabelText('Основание передачи'), {target:{value:'Сверка'}});
}
it('shows only this scene and requires explicit operator and field consent before sending', async () => {
  vi.mocked(api).mockResolvedValue(preview);
  show(); await chooseAnchor();
  expect(screen.getByText(/весь текст текущей сцены/)).toBeTruthy();
  expect(screen.getByText(/Это решение о передаче данных/)).toBeTruthy();
  expect(screen.getAllByText(/gigachat · giga/).length).toBeGreaterThan(0);
  expect((screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}) as HTMLButtonElement).disabled).toBe(true);
  expect(vi.mocked(api)).toHaveBeenCalledTimes(1);
  expect(vi.mocked(api).mock.calls[0][0]).toBe('/projects/p/scenes/s/anchor-disclosures');
  ready(); expect((screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}) as HTMLButtonElement).disabled).toBe(false);
});
it('keeps the same idempotency key and payload across a network failure and shows each model result', async () => {
  vi.mocked(api).mockImplementation(async (path, init) => {
    if (path.endsWith('/task')) return task;
    if (!init) return preview;
    if (vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST').length === 1) throw new Error('Сеть недоступна');
    return task;
  });
  show(); await chooseAnchor(); ready();
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText('Сеть недоступна');
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText(/Проверяющий 1:/);
  expect(screen.getByText(/Есть возражение/)).toBeTruthy();
  const posts = vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST');
  expect(posts).toHaveLength(2); expect(posts[0]).toEqual(posts[1]);
  expect(JSON.parse(String(posts[0][1]?.body))).toMatchObject({operator:'owner', expected_revision_id:'rev',
    expected_canon_head_id:'head', anchor_id:'a', expected_anchor_version:2, fields:['value'], supporting_quotes:['Тим взял письмо.'],
    reviewers:[{connection_id:'c1',model:'giga',family:'chatCompletions'}, {connection_id:'c2',model:'ds',family:'chatCompletions'}]});
  const persisted = localStorage.getItem('bookfactory:anchor-disclosure:p:s:a') || '';
  expect(persisted).not.toContain('Тим взял письмо'); expect(persisted).not.toContain('Сверка');
  await waitFor(() => expect(screen.getByText(/личность не проверялась/)).toBeTruthy());
});
it('does not send if the two choices are from the same provider', async () => {
  vi.mocked(api).mockResolvedValue(preview); show();
  await chooseAnchor(); ready();
  fireEvent.change(screen.getByLabelText('Вторая модель'), {target:{value:JSON.stringify(['c1','giga','chatCompletions'])}});
  expect(screen.getByText('Для независимой сверки нужны разные провайдеры.')).toBeTruthy();
  expect((screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}) as HTMLButtonElement).disabled).toBe(true);
  expect(vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST')).toHaveLength(0);
});
it('uses a visible larger output allowance for DeepSeek Flash and leaves the other reviewer untouched', async () => {
  const flash = {...preview, models:[preview.models[0], {...preview.models[1], model:'deepseek-flash'}]};
  vi.mocked(api).mockImplementation(async (path, init) => init?.method === 'POST' || path.endsWith('/task') ? task : flash);
  show(); await chooseAnchor();
  fireEvent.click(screen.getByLabelText('Значение'));
  fireEvent.change(screen.getByLabelText('Кто принимает решение'), {target:{value:'owner'}});
  fireEvent.change(screen.getByLabelText('Первая модель'), {target:{value:JSON.stringify(['c1','giga','chatCompletions'])}});
  fireEvent.change(screen.getByLabelText('Вторая модель'), {target:{value:JSON.stringify(['c2','deepseek-flash','chatCompletions'])}});
  expect((screen.getByLabelText('Лимит ответа — вторая модель') as HTMLSelectElement).value).toBe('16000');
  expect(screen.getByText(/может повысить стоимость/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Дословные цитаты текущей сцены, по одной в строке'), {target:{value:'Тим взял письмо.'}});
  fireEvent.change(screen.getByLabelText('Основание передачи'), {target:{value:'Сверка'}});
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await waitFor(() => expect(vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST')).toHaveLength(1));
  const body = JSON.parse(String(vi.mocked(api).mock.calls.find(c => c[1]?.method === 'POST')?.[1]?.body));
  expect(body.reviewers).toEqual([{connection_id:'c1',model:'giga',family:'chatCompletions'},
    {connection_id:'c2',model:'deepseek-flash',family:'chatCompletions',output_limit:16000}]);
});
it('can recover an old standard-limit request without silently changing its frozen body', async () => {
  const flash = {...preview, models:[preview.models[0], {...preview.models[1], model:'deepseek-flash'}]};
  vi.mocked(api).mockImplementation(async (path, init) => {
    if (path.endsWith('/task')) return task;
    if (!init) return flash;
    if (vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST').length === 1) throw new Error('Потерян ответ');
    return task;
  });
  show(); await chooseAnchor();
  fireEvent.click(screen.getByLabelText('Значение'));
  fireEvent.change(screen.getByLabelText('Кто принимает решение'), {target:{value:'owner'}});
  fireEvent.change(screen.getByLabelText('Первая модель'), {target:{value:JSON.stringify(['c1','giga','chatCompletions'])}});
  fireEvent.change(screen.getByLabelText('Вторая модель'), {target:{value:JSON.stringify(['c2','deepseek-flash','chatCompletions'])}});
  fireEvent.change(screen.getByLabelText('Лимит ответа — вторая модель'), {target:{value:''}});
  fireEvent.change(screen.getByLabelText('Дословные цитаты текущей сцены, по одной в строке'), {target:{value:'Тим взял письмо.'}});
  fireEvent.change(screen.getByLabelText('Основание передачи'), {target:{value:'Сверка'}});
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText('Потерян ответ');
  fireEvent.change(screen.getByLabelText('Лимит ответа — вторая модель'), {target:{value:'16000'}});
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText(/Верните прежние данные/);
  expect(vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST')).toHaveLength(1);
  fireEvent.change(screen.getByLabelText('Лимит ответа — вторая модель'), {target:{value:''}});
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText(/Проверяющий 1:/);
  const posts = vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST');
  expect(posts).toHaveLength(2); expect(posts[0]).toEqual(posts[1]);
  expect(JSON.parse(String(posts[0][1]?.body)).reviewers[1]).not.toHaveProperty('output_limit');
});
it('allows correcting a definite preflight refusal with the same key, but not a generic 409', async () => {
  const flash = {...preview, models:[preview.models[0], {...preview.models[1], model:'deepseek-flash'}]};
  let first = true;
  vi.mocked(api).mockImplementation(async (path, init) => {
    if (path.endsWith('/task')) return task;
    if (!init) return flash;
    if (first) { first = false; throw new ApiError(409, 'Лимит недоступен', {detail:{code:'disclosure_preflight_not_started'}}); }
    return task;
  });
  show(); await chooseAnchor();
  fireEvent.click(screen.getByLabelText('Значение'));
  fireEvent.change(screen.getByLabelText('Кто принимает решение'), {target:{value:'owner'}});
  fireEvent.change(screen.getByLabelText('Первая модель'), {target:{value:JSON.stringify(['c1','giga','chatCompletions'])}});
  fireEvent.change(screen.getByLabelText('Вторая модель'), {target:{value:JSON.stringify(['c2','deepseek-flash','chatCompletions'])}});
  fireEvent.change(screen.getByLabelText('Дословные цитаты текущей сцены, по одной в строке'), {target:{value:'Тим взял письмо.'}});
  fireEvent.change(screen.getByLabelText('Основание передачи'), {target:{value:'Сверка'}});
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText('Лимит недоступен');
  fireEvent.change(screen.getByLabelText('Лимит ответа — вторая модель'), {target:{value:''}});
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText(/Проверяющий 1:/);
  const posts = vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST');
  expect(posts).toHaveLength(2);
  expect(new Headers(posts[0][1]?.headers).get('Idempotency-Key')).toBe(new Headers(posts[1][1]?.headers).get('Idempotency-Key'));
  expect(JSON.parse(String(posts[0][1]?.body)).reviewers[1].output_limit).toBe(16000);
  expect(JSON.parse(String(posts[1][1]?.body)).reviewers[1]).not.toHaveProperty('output_limit');
});
it('does not allow changing a request after a generic 409', async () => {
  vi.mocked(api).mockImplementation(async (_path, init) => {
    if (!init) return preview;
    throw new ApiError(409, 'Сверка уже выполняется', {detail:'Сверка уже выполняется'});
  });
  show(); await chooseAnchor(); ready();
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText('Сверка уже выполняется');
  fireEvent.change(screen.getByLabelText('Основание передачи'), {target:{value:'Другое'}});
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText(/Верните прежние данные/);
  expect(vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST')).toHaveLength(1);
});
it.each([409, 422])('can recover the earlier body if a parallel request won and the edited body gets %s', async (status) => {
  const flash = {...preview, models:[preview.models[0], {...preview.models[1], model:'deepseek-flash'}]};
  vi.mocked(api).mockImplementation(async (path, init) => {
    if (path.endsWith('/task')) return task;
    if (!init) return flash;
    const n = vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST').length;
    if (n === 1) throw new ApiError(409, 'Лимит недоступен', {detail:{code:'disclosure_preflight_not_started'}});
    if (n === 2) throw new ApiError(status, 'Запрос отклонён', {detail:'invalid'});
    return task;
  });
  show(); await chooseAnchor();
  fireEvent.click(screen.getByLabelText('Значение'));
  fireEvent.change(screen.getByLabelText('Кто принимает решение'), {target:{value:'owner'}});
  fireEvent.change(screen.getByLabelText('Первая модель'), {target:{value:JSON.stringify(['c1','giga','chatCompletions'])}});
  fireEvent.change(screen.getByLabelText('Вторая модель'), {target:{value:JSON.stringify(['c2','deepseek-flash','chatCompletions'])}});
  fireEvent.change(screen.getByLabelText('Дословные цитаты текущей сцены, по одной в строке'), {target:{value:'Тим взял письмо.'}});
  fireEvent.change(screen.getByLabelText('Основание передачи'), {target:{value:'Сверка'}});
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText('Лимит недоступен');
  fireEvent.change(screen.getByLabelText('Лимит ответа — вторая модель'), {target:{value:''}});
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText('Запрос отклонён');
  fireEvent.change(screen.getByLabelText('Лимит ответа — вторая модель'), {target:{value:'16000'}});
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText(/Проверяющий 1:/);
  const posts = vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST');
  expect(posts).toHaveLength(3);
  expect(posts[0]).toEqual(posts[2]);
  expect(new Headers(posts[0][1]?.headers).get('Idempotency-Key')).toBe(new Headers(posts[1][1]?.headers).get('Idempotency-Key'));
});
it('retains the result in scene history after the hidden field is resolved', async () => {
  vi.mocked(api).mockResolvedValue({...preview, anchors: [], tasks: [{...task, proof_current:false}]}); show();
  await screen.findByText('Для текущей принятой версии сцены скрытых полей нет.');
  fireEvent.click(screen.getByText('Текущая версия · Две проверки завершены'));
  expect(screen.getByText(/Есть возражение/)).toBeTruthy();
  expect(screen.getByText('Подтверждение устарело или заменено и сейчас не используется.')).toBeTruthy();
  expect(vi.mocked(api)).toHaveBeenCalledTimes(1);
});
it('distinguishes actual response id from a provider response-header request id', async () => {
  const withIds = {...task,
    first_result: {...task.first_result, response_id:'response-1', provider_request_id:'header-1', identifier_source:'response_header'},
    second_result: {...task.second_result, response_id:null, provider_request_id:'not-from-header', identifier_source:'body'}};
  vi.mocked(api).mockResolvedValue({...preview, anchors: [], tasks: [withIds]}); show();
  await screen.findByText('Текущая версия · Две проверки завершены');
  fireEvent.click(screen.getByText('Текущая версия · Две проверки завершены'));
  expect(screen.getByText('response-1')).toBeTruthy();
  expect(screen.getByText('header-1')).toBeTruthy();
  expect(screen.getByText(/ID запроса провайдера \(заголовок ответа\)/)).toBeTruthy();
  expect(screen.queryByText('not-from-header')).toBeNull();
});
it('resolves only valid scene-local citation identifiers and retains legacy literal quotations', async () => {
  const withEvidence = {...task, supporting_quotes:['Первая цитата.', 'Вторая цитата.'],
    first_result: {...task.first_result, output:{...task.first_result.output, field_assessments:[
      {field:'value', status:'PASS', reason:'Сверено по цитатам', citation_ids:['Q2','Q1','Q0','Q3','X1','Q99999999999999999999']}
    ]}},
    second_result: {...task.second_result, output:{...task.second_result.output, field_assessments:[
      {field:'subject', status:'PASS', reason:'Старое доказательство', quote:'Историческая цитата.'}
    ]}}};
  vi.mocked(api).mockResolvedValue({...preview, anchors: [], tasks: [withEvidence]}); show();
  await screen.findByText('Текущая версия · Две проверки завершены');
  fireEvent.click(screen.getByText('Текущая версия · Две проверки завершены'));
  const row = screen.getByText(/Сверено по цитатам/).closest('p')!;
  expect(within(row).getByText('Вторая цитата.')).toBeTruthy();
  expect(within(row).getByText('Первая цитата.')).toBeTruthy();
  expect(row.querySelectorAll('q')).toHaveLength(2);
  expect(screen.getByText('Историческая цитата.')).toBeTruthy();
});
it('allows a new explicit decision after a known terminal result, without sending automatically', async () => {
  localStorage.setItem('bookfactory:anchor-disclosure:p:s:a', JSON.stringify({key:'old', hash:'old', taskId:'task'}));
  vi.mocked(api).mockImplementation(async path => path.endsWith('/task') ? task : preview);
  show(); await chooseAnchor(); await screen.findByText(/Проверяющий 1:/);
  fireEvent.click(screen.getByRole('button', {name:'Подготовить новую сверку'}));
  expect((screen.getByLabelText('Кто принимает решение') as HTMLSelectElement).value).toBe('');
  expect((screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}) as HTMLButtonElement).disabled).toBe(true);
  expect(vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST')).toHaveLength(0);
});
it('does not offer a new attempt when the previous remote outcome is unknown', async () => {
  localStorage.setItem('bookfactory:anchor-disclosure:p:s:a', JSON.stringify({key:'old', hash:'old', taskId:'task'}));
  vi.mocked(api).mockImplementation(async path => path.endsWith('/task') ? {...task, status:'unknown_remote_outcome'} : preview);
  show(); await chooseAnchor(); await screen.findByText(/Не запускайте эту сверку повторно/);
  expect(screen.queryByRole('button', {name:'Подготовить новую сверку'})).toBeNull();
});
it('blocks a duplicate even when the active task was started in another browser', async () => {
  vi.mocked(api).mockResolvedValue({...preview, tasks:[{...task, status:'running'}]}); show();
  await chooseAnchor(); ready();
  expect(screen.getByText(/Сверка этого факта уже выполняется/)).toBeTruthy();
  expect((screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}) as HTMLButtonElement).disabled).toBe(true);
});
it('recovers a lost POST using only the identical body and key after the server reports an active task', async () => {
  let arrived = false;
  vi.mocked(api).mockImplementation(async (path, init) => {
    if (path.endsWith('/task')) return {...task,status:'unknown_remote_outcome'};
    if (init?.method === 'POST') {
      if (!arrived) { arrived = true; throw new Error('Потерян ответ'); }
      return {...task,status:'unknown_remote_outcome'};
    }
    return {...preview, tasks: arrived ? [{...task,status:'running'}] : []};
  });
  const client = show(); await chooseAnchor(); ready();
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText('Потерян ответ');
  await act(async () => { await client.invalidateQueries({queryKey:['anchor-disclosure-preview','p','s']}); });
  await screen.findByRole('button', {name:'Найти отправленную сверку'});
  fireEvent.change(screen.getByLabelText('Основание передачи'), {target:{value:'Другое основание'}});
  fireEvent.click(screen.getByRole('button', {name:'Найти отправленную сверку'}));
  await screen.findByText(/Верните прежние данные/);
  expect(vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST')).toHaveLength(1);
  fireEvent.change(screen.getByLabelText('Основание передачи'), {target:{value:'Сверка'}});
  fireEvent.click(screen.getByRole('button', {name:'Найти отправленную сверку'}));
  await screen.findByText(/Не запускайте эту сверку повторно/);
  const posts = vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST');
  expect(posts).toHaveLength(2); expect(posts[0]).toEqual(posts[1]);
});
it('refreshes the scene preview after the new task finishes and keeps its result in history', async () => {
  let finished = false;
  vi.mocked(api).mockImplementation(async (path, init) => {
    if (path.endsWith('/task')) { finished = true; return task; }
    if (init?.method === 'POST') return {...task, status:'queued'};
    return finished ? {...preview, anchors:[], tasks:[task]} : {...preview, tasks:[]};
  });
  show(); await chooseAnchor(); ready();
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await screen.findByText('Текущая версия · Две проверки завершены');
  expect(screen.getByText('Для текущей принятой версии сцены скрытых полей нет.')).toBeTruthy();
  expect(vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST')).toHaveLength(1);
  expect(vi.mocked(api).mock.calls.filter(c => !c[1] && c[0] === '/projects/p/scenes/s/anchor-disclosures').length).toBeGreaterThan(1);
});


it('allows an explicitly chosen 128000 budget for a reviewer', async () => {
  vi.mocked(api).mockImplementation(async (path, init) => init?.method === 'POST' || path.endsWith('/task') ? task : preview);
  show(); await chooseAnchor(); ready();
  fireEvent.change(screen.getByLabelText('Лимит ответа — вторая модель'), {target:{value:'128000'}});
  expect(screen.getByText(/запрос может быть дороже/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', {name:'Отправить выбранный факт на сверку'}));
  await waitFor(() => expect(vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST')).toHaveLength(1));
  const post = vi.mocked(api).mock.calls.find(c => c[1]?.method === 'POST');
  expect(JSON.parse(String(post?.[1]?.body)).reviewers[1].output_limit).toBe(128000);
});
