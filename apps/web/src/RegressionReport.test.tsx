// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { QualityFields, qualityValues } from './QualityPolicy';
import { exportReport, RegressionReport, QualityReport, StepReason } from './RegressionReport';
import { RunsPage } from './workspace';

const props = {
  job: 'test', step: 3,
  report: {
    status: 'REJECT', baseline_revision_id: 'first', previous_revision_id: 'second',
    step_percent: 1, cumulative_percent: 8, reasons: ['Потерян рефрен'],
    comparisons: [{
      reference_revision_id: 'first', reviewer: 'critic', model: 'example', candidate_label: 'B',
      verdict: {
        status: 'REJECT', reasons: ['Утрачен голос'],
        reference_score: { total: 89.28, scores: { style: 99 } },
        candidate_score: { total: 93, scores: { style: 80 }, not_applicable: { dialogue: 'Нет реплик' } },
      },
      review: {
        preferred: 'A', rationale: 'Важен повтор',
        dimensions: [{ dimension: 'literary_devices', stronger: 'A',
          quote_a: 'Тише, тише!', quote_b: 'Тише!', explanation: 'Пропал ритм' }],
      },
    }],
  },
};

describe('literary review', () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
  it('distinguishes a successful comparison from changing the draft', () => {
    render(<RegressionReport {...props} report={{status:'PASS'}} />);
    expect(screen.getByText(/какая версия сохранена/)).toBeTruthy();
  });
  it('shows blocking scene findings and distinguishes publication checks', () => {
    render(<QualityReport job="test" step={2} report={{
      total:97, blockers:['HIGH:plot:0'], evidence:[{
        criterion:'plot', severity:'HIGH', quote:'Луна взошла дважды.',
        explanation:'Событие повторяется', recommendation:'Уточнить время',
      }],
    }} />);
    expect(screen.getByText(/Есть препятствия/).textContent).toContain('публикации');
    expect(screen.getByText('Целостность сюжета · Существенное')).toBeTruthy();
    expect(screen.getByText('Уточнить время')).toBeTruthy();
  });
  it('explains that a perfect score reflects missing deductions, not a model verdict', () => {
    render(<QualityReport job="test" step={1} provider="OpenAI" model="example" report={{
      total:100, level:'Отличное качество', blockers:[], scores:{style:100}, evidence:[],
    }} />);
    expect(screen.getByText('Баллы по замечаниям · 100 из 100')).toBeTruthy();
    expect(screen.getByText(/100 означает, что вычетов нет/)).toBeTruthy();
    expect(screen.queryByText(/Отличное качество/, {selector:'p'})).toBeNull();
  });
  it('distinguishes historical second reviews from verified blind reviews', () => {
    const report = {total:100, blockers:[], scores:{style:100}, evidence:[]};
    const {rerender} = render(<QualityReport job="old" step={1} report={report} independentMethod={{}} />);
    expect(screen.getByText(/слепая проверка не подтверждена/)).toBeTruthy();
    rerender(<QualityReport job="new" step={1} report={report} independentMethod={{
      routing:'blind-source-only-v1', step:'blind-source-only-v1',
    }} />);
    expect(screen.getByText(/Слепая проверка: второй модели не передавались/)).toBeTruthy();
    expect(screen.queryByText(/слепая проверка не подтверждена/)).toBeNull();
    rerender(<QualityReport job="incomplete" step={1} report={report} independentMethod={{
      routing:'blind-source-only-v1',
    }} />);
    expect(screen.getByText(/слепая проверка не подтверждена/)).toBeTruthy();
  });
  it('shows the rejected edit despite a higher overall score and explains the loss', () => {
    render(<RegressionReport {...props} />);
    expect(screen.getByText('Правка отклонена').tagName).toBe('H4');
    expect(screen.getByText(/Сравнение с исходной версией · Правка отклонена/, {selector:'summary'})).toBeTruthy();
    expect(screen.getByText('89,28')).toBeTruthy();
    expect(screen.getByText(/100 означает, что вычетов нет/)).toBeTruthy();
    expect(screen.getByText('Неприменимо · Нет реплик')).toBeTruthy();
    expect(screen.getByText(/Пропал ритм/, {selector:'p'}).textContent).toContain('Тише, тише!');
  });
  it('does not imply acceptance for incomplete reviews', () => {
    render(<RegressionReport {...props} report={{status:'PENDING'}} />);
    expect(screen.getByText('Проверка не завершена')).toBeTruthy();
    expect(screen.queryByText('Проверка правки пройдена')).toBeNull();
  });
  const incompleteStep = {
    role: 'quality', status: 'incomplete', revision_id: 'r1', reason: 'Неполная проверка критериев или замечаний',
    output: { coverage: [
      { criterion: 'characters', status: 'INCOMPLETE', reason: 'Нужны сведения о характере героя из предыдущих сцен.', quote: 'Он остался.' },
      { criterion: 'plot', status: 'CHECKED', reason: 'Служебное объяснение', quote: 'Он остался.' },
    ] },
  };
  it('shows only named incomplete criteria, with a unique quotation from the exact revision', () => {
    const source = { revision_id: 'r1', text: 'Он остался. Окно открылось.' };
    const { rerender } = render(<StepReason step={incompleteStep} source={source} />);
    expect(screen.getByText('Характеры персонажей')).toBeTruthy();
    expect(screen.getByText('Нужны сведения о характере героя из предыдущих сцен.')).toBeTruthy();
    expect(screen.getByText('Он остался.', { selector: 'blockquote' })).toBeTruthy();
    expect(screen.queryByText('Служебное объяснение')).toBeNull();
    rerender(<StepReason step={incompleteStep} source={{...source, revision_id: 'new'}} />);
    expect(screen.queryByText('Он остался.', { selector: 'blockquote' })).toBeNull();
    rerender(<StepReason step={incompleteStep} source={{...source, text: 'Он остался. Он остался.'}} />);
    expect(screen.queryByText('Он остался.', { selector: 'blockquote' })).toBeNull();
    rerender(<StepReason step={incompleteStep} source={{...source, text: 'Он ушёл.'}} />);
    expect(screen.queryByText('Он остался.', { selector: 'blockquote' })).toBeNull();
  });
  it('keeps the generic fallback for invalid coverage and other stage statuses', () => {
    const { rerender } = render(<StepReason step={{...incompleteStep, output: { coverage: [{criterion: 'unknown', status: 'INCOMPLETE', reason: 'Не показывать'}] }}} />);
    expect(screen.getByText(incompleteStep.reason)).toBeTruthy();
    expect(screen.queryByText('Не показывать')).toBeNull();
    rerender(<StepReason step={{...incompleteStep, status: 'invalid_quote'}} />);
    expect(screen.getByText(incompleteStep.reason)).toBeTruthy();
    expect(screen.queryByText('Характеры персонажей')).toBeNull();
    rerender(<StepReason step={{...incompleteStep, role: 'editor'}} />);
    expect(screen.queryByText('Характеры персонажей')).toBeNull();
    rerender(<StepReason step={{...incompleteStep, output: { coverage: [
      {...incompleteStep.output.coverage[0], reason: 'Причина '.repeat(130), quote: 'а'.repeat(301)},
    ] }}} source={{revision_id: 'r1', text: 'а'.repeat(301)}} />);
    expect(screen.getByText(/Причина Причина/).textContent).toHaveLength(501);
    expect(screen.queryByText('а'.repeat(301), { selector: 'blockquote' })).toBeNull();
  });
  it('shows a stored incomplete verification in the normal task route before technical data', async () => {
    vi.stubGlobal('scrollTo', vi.fn());
    const step = {...incompleteStep, role: 'quality_verifier'};
    const fetcher = vi.fn(async (url: RequestInfo | URL) => {
      if (String(url).endsWith('/api/v1/jobs/r')) return Response.json({
        id: 'r', project_id: 'p', scene_id: 's', branch_id: 'b', status: 'paused_review', kind: 'write',
        stage: step.role, created_at: '2026-01-01', error: null, steps: [step],
      });
      return Response.json({}, {status: 404});
    });
    vi.stubGlobal('fetch', fetcher);
    render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}>
      <MemoryRouter initialEntries={['/runs?project=p&book=k&run=r']}><RunsPage /></MemoryRouter>
    </QueryClientProvider>);
    const report = await screen.findByRole('region', {name:'Что осталось проверить'});
    expect(within(report).getByText('Характеры персонажей')).toBeTruthy();
    expect(within(report).getByText(step.output.coverage[0].reason)).toBeTruthy();
    expect(within(report).queryByText(step.output.coverage[0].quote)).toBeNull();
    const details = screen.getByText('Технические данные этапа').closest('details')!;
    expect(details.open).toBe(false);
    expect(report.compareDocumentPosition(details) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(fetcher.mock.calls.every(([url]) => !String(url).endsWith('/scenes/s'))).toBe(true);
  });
  it('exports the complete comparison and keeps manuscript Markdown literal', () => {
    const input = {...props, report:{...props.report, reasons:['x\r\n![image](https://example.invalid)']}};
    expect(JSON.parse(exportReport(input, 'json'))).toEqual(input);
    const md = exportReport(input, 'md');
    expect(md).toContain('\n    ![image]');
    expect(md).toContain('Пропал ритм');
    expect(md).toContain('second');
    expect(md).toContain('100 означает, что вычетов нет');
  });
  it('round trips ten criteria, zero weights and custom limits', () => {
    const {container} = render(<form><QualityFields values={{
      lqe_weights:{style:0}, lqe_thresholds:{plot:99}, lqe_uncertainty:0,
    }} /></form>);
    const result = qualityValues(new FormData(container.querySelector('form')!));
    expect(Object.keys(result.lqe_weights)).toHaveLength(10);
    expect(result).toMatchObject({
      lqe_minimum:90, lqe_step_percent:15, lqe_total_percent:30, lqe_uncertainty:0,
      lqe_weights:{style:0, plot:16}, lqe_thresholds:{plot:99, audience:95},
    });
  });
});
