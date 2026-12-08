// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { RunsPage } from './workspace';

vi.mock('./TaskModelTrace', () => ({ TaskModelTrace: () => null }));
vi.mock('./TaskUsageSummary', () => ({ TaskUsageSummary: () => null }));
vi.mock('./TaskStageGraph', () => ({ TaskStageGraph: () => null }));
vi.mock('./InplaceContinuation', () => ({ InplaceContinuation: () => <div>Продолжение этапа</div> }));
vi.mock('./BatchDisclosureRecovery', () => ({ BatchDisclosureRecovery: () => <div>Восстановление исхода</div> }));
vi.mock('./BatchWriterRecovery', () => ({ BatchWriterRecovery: ({kind}:{kind?:string}) => kind === 'specialist' ? <div>Проверка защищённого запроса</div> : null }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function openTask(status:string, linked:boolean) {
  vi.stubGlobal('scrollTo', vi.fn());
  vi.stubGlobal('fetch', vi.fn(async (url:RequestInfo | URL) => {
    const path=String(url);
    if (path.includes('/campaigns?')) return Response.json(linked ? [{id:'c',job_id:'r',workflow_mode:'batch_draft'}] : []);
    if (path.endsWith('/jobs/r')) return Response.json({id:'r',project_id:'p',scene_id:'s',branch_id:'b',kind:'write',
      status,stage:'writer',created_at:'2026-01-01',error:null,routing_snapshot:{sequence:['writer'],batch_draft:{campaign_id:'c'}}});
    return Response.json([]);
  }));
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}>
    <MemoryRouter initialEntries={['/runs?project=p&run=r']}><RunsPage /></MemoryRouter>
  </QueryClientProvider>);
}

it('points an active batch job to its campaign instead of direct controls', async () => {
  openTask('paused_user',true);
  const link=await screen.findByRole('link',{name:'Открыть управление кампанией'});
  await waitFor(() => expect(screen.getByText('Этой задачей управляет кампания.')).toBeTruthy());
  expect(link.getAttribute('href')).toBe('/projects/p/chapters#campaigns');
  expect(screen.queryByRole('button',{name:'Продолжить'})).toBeNull();
  expect(screen.queryByRole('button',{name:'Отменить'})).toBeNull();
  expect(screen.queryByText('Продолжение этапа')).toBeNull();
  expect(screen.getByText('Задача приостановлена вместе с кампанией.')).toBeTruthy();
});

it('retains the independent unknown-outcome recovery and the legacy standalone controls', async () => {
  openTask('waiting_disclosure',true);
  await screen.findByText('Этой задачей управляет кампания.');
  expect(screen.getByText('Восстановление исхода')).toBeTruthy();
  cleanup();vi.unstubAllGlobals();
  openTask('paused_user',false);
  expect(await screen.findByRole('button',{name:'Продолжить'})).toBeTruthy();
  expect(screen.getByRole('button',{name:'Отменить'})).toBeTruthy();
  expect(screen.queryByText('Этой задачей управляет кампания.')).toBeNull();
});

it('offers the protected-source recovery on an unknown task', async () => {
  openTask('unknown_remote_outcome',true);
  expect(await screen.findByText('Проверка защищённого запроса')).toBeTruthy();
  expect(screen.queryByRole('button',{name:'Продолжить'})).toBeNull();
});
