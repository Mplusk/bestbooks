// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { QualityFields, qualityValues } from './QualityPolicy';
import { exportReport, RegressionReport, QualityReport } from './RegressionReport';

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
  afterEach(cleanup);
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
