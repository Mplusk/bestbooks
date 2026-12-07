// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest';
import {cleanup,fireEvent,render,screen} from '@testing-library/react';
import {QueryClient,QueryClientProvider} from '@tanstack/react-query';
import {SemanticAutoCarryHistory} from './SemanticAutoCarryHistory';

afterEach(()=>{cleanup();vi.unstubAllGlobals();});

it('explains a durable stop without claiming the proof is current',async()=>{
  const fetcher=vi.fn().mockResolvedValue(Response.json({items:[
    {id:'a',book_id:'b',chapter_title:'Дорога',scene_title:'Письмо',attempts:3,status:'blocked',reason:'route_changed'},
    {id:'other',book_id:'different',chapter_title:'Другая книга',attempts:3,status:'blocked',reason:'source_changed'},
  ],truncated:false,current_proof_checked:false,can_reuse_checks:false}));
  vi.stubGlobal('fetch',fetcher);
  render(<QueryClientProvider client={new QueryClient()}><SemanticAutoCarryHistory projectId="p" bookId="b" /></QueryClientProvider>);
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('Показать остановки автоматических проверок'));
  expect(await screen.findByText('Дорога')).toBeTruthy();
  expect(screen.getByText(/Автоматический перенос остановлен · попыток: 3 из 3/)).toBeTruthy();
  expect(screen.getByText(/Настройки выбранных моделей/)).toBeTruthy();
  expect(screen.getByText(/актуальность проверок здесь не подтверждается/)).toBeTruthy();
  expect(screen.queryByText('Другая книга')).toBeNull();
  expect(fetcher.mock.calls[0][0]).toBe('/api/v1/projects/p/semantic-auto-carry-attempts');
});
