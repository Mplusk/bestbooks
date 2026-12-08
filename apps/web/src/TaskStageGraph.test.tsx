// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { TaskStageGraph } from './TaskStageGraph';

afterEach(() => { cleanup(); sessionStorage.clear(); vi.unstubAllGlobals(); });
const stage = (index: number, role: string, state: string, result: unknown = null) => ({ index, role, state,
  sequence_predecessor: index ? index - 1 : null, record_count: result ? 1 : 0, result });
const response = (runId: string, changes: Record<string, unknown> = {}) => ({ run_id: runId, run_status: 'running',
  sequence_source: 'recorded', current_index: 1, stage_count: 2, unindexed_record_count: 0, limitations: [],
  stages: [stage(0, 'writer', 'recorded', {source:'recorded',origin_run_id:null,transport:'provider',provider:'ollama',actual_model:'actual'}),
    stage(1, 'editor', 'unknown_outcome')], ...changes });
const show = (runId = 'one', continuationAnchor?: string) => {
  const client = new QueryClient({defaultOptions:{queries:{retry:false}}});
  return render(<QueryClientProvider client={client}><MemoryRouter><TaskStageGraph runId={runId}
    continuationAnchor={continuationAnchor} /></MemoryRouter></QueryClientProvider>);
};
const json = (v: unknown, status = 200) => new Response(JSON.stringify(v), {status, headers:{'Content-Type':'application/json'}});

it('keeps continuation recovery visible for a cancelled origin',async()=>{
  sessionStorage.setItem('bookfactory.review-stage-selection.v1:one',JSON.stringify({
    stage:5,key:'00000000-0000-4000-8000-000000000001',taskId:null}));
  const fetcher=vi.fn(async (url:string)=>url.endsWith('/stage-graph') ? json(response('one',{run_status:'cancelled'}))
    : url.endsWith('/resume-options') ? json({method:'lqe-resume-options-v1',run_id:'one',executable_graph:false,
      options:[{stage_index:5,role:'quality_verifier',candidate:false,completed_result_recorded:true,reason:'Исходный запуск завершён.'}]})
    : json({id:'continued',retry_of:'one',kind:'write'}));
  vi.stubGlobal('fetch',fetcher);show();
  fireEvent.click(await screen.findByText('Выбрать этап продолжения'));
  await screen.findByText('Исходный запуск завершён.');
  fireEvent.click(await screen.findByRole('button',{name:'Проверить отправку с прежним ключом'}));
  expect((await screen.findByRole('link',{name:'Открыть созданную задачу'})).getAttribute('href'))
    .toBe('/runs?run=continued#task-details');
  sessionStorage.clear();
});

it('shows ordered saved stages without claiming success or safe repeat', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json(response('one'))));
  show();
  expect(await screen.findByText('Написание сцены')).toBeTruthy();
  const list = screen.getByRole('list');
  const entries = within(list).getAllByRole('listitem');
  expect(entries[0].textContent).toContain('Результат записан');
  expect(entries[1].textContent).toContain('Исход неизвестен');
  expect(screen.getByText(/не полный граф зависимостей/)).toBeTruthy();
  expect(screen.getByText(/не являются независимым подтверждением/)).toBeTruthy();
  expect(screen.queryByRole('button', {name:/продолжить/i})).toBeNull();
});

it('shows who independently checked style and distinguishes provider and test evidence', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json(response('one', {
    stages: [stage(0, 'style_reviewer', 'recorded'), stage(1, 'quality', 'queued')],
    execution_graph: {nodes: [{type: 'style_confirmation', index: 0, state: 'recorded',
      model_result: {actual_model: 'fixture-critic', transport: 'test', assessment: 'INCONCLUSIVE'}}]},
  }))));
  show();
  const marker = await screen.findByText('Независимое подтверждение стиля');
  const style = marker.closest('li');
  expect(style?.textContent).toContain('Для вывода недостаточно данных.');
  expect(style?.textContent).toContain('Модель в записи: fixture-critic.');
  expect(style?.textContent).toContain('В записи указан тестовый транспорт.');
  expect(style?.textContent).not.toContain('В записи указан ответ провайдера.');
});

it('shows the conditional edit and recheck paths from the saved plan', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json(response('one', {
    execution_graph: {plan_version: 'scene-execution-dag-v3', nodes: [], edit_branch: {
      stages: ['editor', 'regression_previous'], optional: 'regression_original',
      retry_stages: ['scene_local_preflight', 'extractor', 'continuity_reviewer', 'style_reviewer'],
    }},
  }))));
  show();
  fireEvent.click(await screen.findByText('Маршрут при редактуре'));
  expect(screen.getByText('Точечная редактура → Сравнение с предыдущей версией')).toBeTruthy();
  expect(screen.getByText(/также проводится сравнение с исходной версией/)).toBeTruthy();
  expect(screen.getByText('Локальная проверка текста → Извлечение фактов → Проверка канона → Проверка стиля')).toBeTruthy();
});

it('shows a materialized edit cycle and a conditional second cycle', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json(response('one', {
    stages: [stage(0, 'quality_verifier', 'recorded'), stage(1, 'editor', 'queued')],
    execution_graph: {plan_version: 'scene-execution-dag-v3', nodes: [], edit_branch: {
      stages: ['editor', 'regression_previous'], retry_stages: ['scene_local_preflight', 'extractor'],
    }, edit_cycles: [
      {number: 1, state: 'scheduled', editor_index: 1, decision_index: 0},
      {number: 2, state: 'conditional', editor_index: null, decision_index: null},
    ]},
  }))));
  show();
  fireEvent.click(await screen.findByText('Маршрут при редактуре'));
  const cycles = within(screen.getByRole('list', {name: 'Редакторские циклы задачи'})).getAllByRole('listitem');
  expect(cycles[0].textContent).toContain('Цикл 1. Включён в маршрут задачи.');
  expect(within(cycles[0]).getByRole('link', {name:'К этапу редактуры'}).getAttribute('href')).toBe('#task-stage-1');
  expect(cycles[1].textContent).toContain('Цикл 2. Возможен при выполнении условий.');
  expect(within(cycles[1]).queryByRole('link')).toBeNull();
});

it('shows rejected attempts and jumps to the existing continuation without a duplicate request', async () => {
  const fetcher = vi.fn(async (_path: string) => json(response('one', {
    run_status: 'paused_user', stages: [stage(0, 'writer', 'recorded'), {
      ...stage(1, 'quality', 'paused'), record_count: 1, checkpoint: {
        last_status: 'invalid_quote', quote_rejections: 1, revision_id: 'scene-r2', result_revision_id: null,
        provider: 'ollama', actual_model: 'fixture', transport: 'test', regression_status: null,
      },
    }],
  })));
  vi.stubGlobal('fetch', fetcher);
  show('one', 'resume-stage');
  const title = await screen.findByText('Литературная оценка');
  const active = within(title.closest('li')!);
  expect(title.closest('li')?.getAttribute('aria-current')).toBe('step');
  expect(active.getByText('Отклонено попыток из-за цитаты: 1.')).toBeTruthy();
  expect(active.getByRole('link', {name:'Проверить возможность продолжения'}).getAttribute('href')).toBe('#resume-stage');
  fireEvent.click(active.getByText('Контрольная точка этапа 2'));
  expect(active.getByText('Цитата отклонена.')).toBeTruthy();
  expect(active.getByText('scene-r2')).toBeTruthy();
  expect(active.getByText('fixture')).toBeTruthy();
  expect(fetcher.mock.calls.every(([path]) => !path.includes('/resume-here'))).toBe(true);
});

it('distinguishes reused, test, unknown and hypothetical legacy information', async () => {
  const reused = {source:'reused',origin_run_id:'old/1',transport:'test',provider:null,actual_model:null};
  const unknown = {source:'unrecognized',origin_run_id:null,transport:'new',provider:null,actual_model:null};
  vi.stubGlobal('fetch', vi.fn(async () => json(response('one', {sequence_source:'current_code_default',
    unindexed_record_count:2, limitations:['История неполная'], stages:[stage(0,'editor','recorded',reused),
      stage(1,'editor','new_state',unknown)]}))));
  show();
  expect(await screen.findByText(/исторический порядок этого запуска не сохранён/)).toBeTruthy();
  expect(screen.getByText(/Использован прежний ответ; это не новый вызов/)).toBeTruthy();
  expect(screen.getByText(/тестовый транспорт/)).toBeTruthy();
  expect(screen.getByText(/Транспорт неизвестен/)).toBeTruthy();
  expect(screen.getByText(/Состояние неизвестно/)).toBeTruthy();
  expect(screen.getByText(/Записей без позиции в последовательности: 2/)).toBeTruthy();
  expect(screen.getByRole('link',{name:'Открыть исходную задачу'}).getAttribute('href')).toBe('/runs?run=old%2F1#task-details');
});

it('fails closed on malformed or mismatched run data', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json(response('other'))));
  show();
  expect((await screen.findByRole('alert')).textContent).toContain('неполные или неподдерживаемые');
  expect(screen.queryByText('Написание сцены')).toBeNull();
});

it('offers retry on failure without showing previous data as current', async () => {
  const fetcher = vi.fn().mockResolvedValueOnce(json({detail:'error'}, 403)).mockResolvedValueOnce(json(response('one')));
  vi.stubGlobal('fetch', fetcher);
  show();
  expect((await screen.findByRole('alert')).textContent).toContain('Состояние этапов неизвестно');
  fireEvent.click(screen.getByRole('button',{name:'Повторить загрузку этапов'}));
  expect(await screen.findByText('Написание сцены')).toBeTruthy();
});

it('does not show results from a previous run after navigation', async () => {
  const fetcher = vi.fn(async (url: RequestInfo | URL) => {
    const path = String(url);
    if (path.includes('/old/')) return new Promise<Response>(resolve => setTimeout(() => resolve(json(response('old'))), 40));
    return json(response('new', {stages:[stage(0,'extractor','running')],stage_count:1,current_index:0}));
  });
  vi.stubGlobal('fetch', fetcher);
  const client = new QueryClient({defaultOptions:{queries:{retry:false}}});
  const tree = (id: string) => <QueryClientProvider client={client}><MemoryRouter><TaskStageGraph key={id} runId={id}/></MemoryRouter></QueryClientProvider>;
  const view = render(tree('old'));
  view.rerender(tree('new'));
  expect(await screen.findByText('Извлечение фактов')).toBeTruthy();
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  expect(screen.queryByText('Написание сцены')).toBeNull();
});

it('does not load an empty selection and encodes a selected identifier', async () => {
  const fetcher = vi.fn(async (_url: RequestInfo | URL) => json(response('a/b ?')));
  vi.stubGlobal('fetch', fetcher);
  const view = show('');
  expect(fetcher).not.toHaveBeenCalled();
  view.unmount();
  show('a/b ?');
  expect(await screen.findByText('Написание сцены')).toBeTruthy();
  expect(String(fetcher.mock.calls[0][0])).toContain('/jobs/a%2Fb%20%3F/stage-graph');
});

it('handles an empty saved sequence without declaring completion', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json(response('one', {stages:[],stage_count:0,current_index:null}))));
  show();
  expect(await screen.findByText('Последовательность не сохранена или не распознана.')).toBeTruthy();
  expect(screen.queryByText('Результат записан')).toBeNull();
});

it('shows a recorded server validation without treating it as a current publication gate', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json(response('one', {execution_graph:{nodes:[
    {type:'server_validation', recorded_status:'PASS', result_recorded:true}
  ], edges:[], future_branches_known:false}}))));
  show();
  expect(await screen.findByText('Итоговая проверка сервера')).toBeTruthy();
  expect(screen.getByText(/В истории записано: пройдена/).textContent).toContain('Актуальность результата нужно проверять отдельно');
});

it('shows a pending gate and the edit loop on a frozen writing route', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json(response('one', {execution_graph:{
    plan_version:'scene-execution-dag-v3', edit_branch:{entry:'quality_verifier',
      stages:['editor','regression_previous'], retry_stages:['scene_local_preflight','extractor','style_reviewer']},
    terminal_transition:'current_independent_quality_result',
    nodes:[{id:'stage:1', type:'stage', index:1, transition:'quality_verifier_current'},
      {id:'final:old', type:'server_validation', recorded_status:'FAIL', result_recorded:true, from_previous_cycle:true},
      {id:'final:pending', type:'server_validation', state:'queued', result_recorded:false}], edges:[],
  }}))));
  show();
  expect(await screen.findByText('Показан сохранённый маршрут задачи до итоговой проверки.')).toBeTruthy();
  expect(screen.getByText('Маршрут при редактуре')).toBeTruthy();
  expect(screen.getByText(/В очереди Нужна независимая литературная проверка/)).toBeTruthy();
  expect(screen.getByText(/Прошлый цикл. В истории записано: не пройдена/)).toBeTruthy();
  expect(screen.getByText('Нужна независимая оценка замечаний к этой версии.')).toBeTruthy();
  expect(screen.queryByText('Запись проверки неполная.')).toBeNull();
});

it('hides an earlier snapshot after an update failure', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(json(response('one'))).mockResolvedValueOnce(json({detail:'failed'}, 500)));
  const client = new QueryClient({defaultOptions:{queries:{retry:false}}});
  render(<QueryClientProvider client={client}><MemoryRouter><TaskStageGraph runId="one"/></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText('Написание сцены')).toBeTruthy();
  await client.refetchQueries({queryKey:['job-stage-graph','one']});
  expect(await screen.findByRole('alert')).toBeTruthy();
  expect(screen.queryByText('Написание сцены')).toBeNull();
});

it('marks cached data while a refresh is in progress', async () => {
  let finish: ((response: Response) => void) | undefined;
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(json(response('one')))
    .mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve; })));
  const client = new QueryClient({defaultOptions:{queries:{retry:false}}});
  render(<QueryClientProvider client={client}><MemoryRouter><TaskStageGraph runId="one"/></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText('Написание сцены')).toBeTruthy();
  const refreshing = client.refetchQueries({queryKey:['job-stage-graph','one']});
  expect((await screen.findByRole('status')).textContent).toContain('показаны последние полученные данные');
  finish!(json(response('one')));
  await refreshing;
  await waitFor(() => expect(screen.queryByRole('status')).toBeNull());
});
