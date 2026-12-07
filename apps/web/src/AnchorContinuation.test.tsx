// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useState } from 'react';
import { AnchorContinuation } from './AnchorContinuation';
import { api } from './api';

vi.mock('./api', async original => ({ ...(await original<typeof import('./api')>()), api: vi.fn() }));
beforeEach(() => { localStorage.clear(); vi.stubGlobal('crypto', { randomUUID: () => 'continue-key' }); });
afterEach(() => { cleanup(); vi.resetAllMocks(); vi.unstubAllGlobals(); });
function show(allowed: boolean) { const client = new QueryClient({defaultOptions:{queries:{retry:false}}});
  return render(<QueryClientProvider client={client}><AnchorContinuation project="p" scene="s" sourceId="old" allowed={allowed} /></QueryClientProvider>); }

it('requires explicit operator, submits the second phase only and keeps the key on a network failure', async () => {
  vi.mocked(api).mockImplementation(async (_path, init) => {
    if (!init) return {id:'next', status:'running', phase:'second', error:null};
    if (vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST').length === 1) throw new Error('Сеть недоступна');
    return {id:'next', status:'queued', phase:'second', error:null};
  });
  show(true);
  expect(screen.getByText(/Первый подтверждённый результат сохранится/)).toBeTruthy();
  const button = screen.getByRole('button', {name:'Продолжить только вторую проверку'}) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText('Кто продолжает проверку'), {target:{value:'delegated_codex'}});
  fireEvent.click(button); await screen.findByText('Сеть недоступна');
  fireEvent.click(button); await screen.findByText(/Продолжение: Выполняется/);
  const posts = vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST');
  expect(posts).toHaveLength(2); expect(posts[0]).toEqual(posts[1]);
  expect(posts[0][0]).toBe('/projects/p/scenes/s/anchor-disclosures/old/continue');
  expect(JSON.parse(String(posts[0][1]?.body))).toEqual({operator:'delegated_codex', output_limit:16000});
  expect(new Headers(posts[0][1]?.headers).get('Idempotency-Key')).toBe('continue-key');
});
it('does not offer or send a continuation when the server does not allow it', () => {
  show(false);
  expect(screen.queryByRole('button', {name:'Продолжить только вторую проверку'})).toBeNull();
  expect(vi.mocked(api)).not.toHaveBeenCalled();
});
it('keeps an unknown remote outcome visible and never offers another attempt', async () => {
  localStorage.setItem('bookfactory:anchor-continuation:p:s:old', JSON.stringify({key:'prior',operator:'owner',taskId:'next'}));
  vi.mocked(api).mockResolvedValue({id:'next', status:'unknown_remote_outcome', phase:'second', error:null});
  show(false); await screen.findByText('Не повторяйте обращение до выяснения результата.');
  expect(screen.queryByRole('button', {name:'Продолжить только вторую проверку'})).toBeNull();
  await waitFor(() => expect(vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST')).toHaveLength(0));
});
it('recovers the exact sent key after eligibility disappears without starting another attempt', async () => {
  vi.mocked(api).mockImplementation(async (_path, init) => {
    if (!init) return {id:'next', status:'unknown_remote_outcome', phase:'second', error:null};
    if (vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST').length === 1) throw new Error('Потерян ответ');
    return {id:'next', status:'unknown_remote_outcome', phase:'second', error:null};
  });
  const client = new QueryClient({defaultOptions:{queries:{retry:false}}});
  function Harness() { const [allowed, setAllowed] = useState(true); return <QueryClientProvider client={client}>
    <button onClick={() => setAllowed(false)}>Обновить допуск</button>
    <AnchorContinuation project="p" scene="s" sourceId="old" allowed={allowed} />
  </QueryClientProvider>; }
  render(<Harness />);
  fireEvent.change(screen.getByLabelText('Кто продолжает проверку'), {target:{value:'owner'}});
  fireEvent.click(screen.getByRole('button', {name:'Продолжить только вторую проверку'}));
  await screen.findByText('Потерян ответ'); fireEvent.click(screen.getByText('Обновить допуск'));
  fireEvent.change(screen.getByLabelText('Кто продолжает проверку'), {target:{value:'delegated_codex'}});
  fireEvent.click(screen.getByRole('button', {name:'Найти отправленное продолжение'}));
  await screen.findByText(/Выберите того же оператора/);
  expect(vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST')).toHaveLength(1);
  fireEvent.change(screen.getByLabelText('Кто продолжает проверку'), {target:{value:'owner'}});
  fireEvent.click(screen.getByRole('button', {name:'Найти отправленное продолжение'}));
  await screen.findByText('Не повторяйте обращение до выяснения результата.');
  const posts = vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST');
  expect(posts).toHaveLength(2); expect(posts[0]).toEqual(posts[1]);
  expect(screen.queryByRole('button', {name:'Продолжить только вторую проверку'})).toBeNull();
});


it('freezes an explicit 128000 limit for retry and retains a legacy 16000 request', async () => {
  vi.mocked(api).mockImplementation(async (_path, init) => {
    if (!init) return {id:'next',status:'running',phase:'second',error:null};
    if (vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST').length === 1) throw new Error('Сеть недоступна');
    return {id:'next',status:'queued',phase:'second',error:null};
  });
  const view = show(true);
  fireEvent.change(screen.getByLabelText('Кто продолжает проверку'), {target:{value:'owner'}});
  fireEvent.change(screen.getByLabelText('Лимит ответа второй модели, токенов'), {target:{value:'128000'}});
  fireEvent.click(screen.getByRole('button', {name:'Продолжить только вторую проверку'}));
  await screen.findByText('Сеть недоступна');
  expect((screen.getByLabelText('Лимит ответа второй модели, токенов') as HTMLInputElement).disabled).toBe(true);
  view.unmount();
  show(false);
  fireEvent.change(screen.getByLabelText('Кто продолжает проверку'), {target:{value:'owner'}});
  fireEvent.click(screen.getByRole('button', {name:'Найти отправленное продолжение'}));
  await screen.findByText(/Продолжение: Выполняется/);
  const posts = vi.mocked(api).mock.calls.filter(c => c[1]?.method === 'POST');
  expect(posts).toHaveLength(2); expect(posts[0]).toEqual(posts[1]);
  expect(JSON.parse(String(posts[0][1]?.body)).output_limit).toBe(128000);
});
