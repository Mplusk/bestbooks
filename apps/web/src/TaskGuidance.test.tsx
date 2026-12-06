// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom';
import type { Job } from './api';
import { TaskGuidance } from './TaskGuidance';

afterEach(cleanup);
const base: Job = { id: 'r', project_id: 'p', scene_id: 's', kind: 'review', status: 'paused_review', stage: 'done', created_at: '2026-01-01', error: null };
const show = (job: Job) => render(<MemoryRouter><TaskGuidance job={job} /></MemoryRouter>);

it('explains incomplete coverage with concrete next actions without claiming success', () => {
  show({ ...base, steps: [{ role: 'final_validate', status: 'INCONCLUSIVE', output: {
    status: 'INCONCLUSIVE', coverage: { not_run: ['ambiguous_or_unknown_entity', 'fact_time_anchor_missing'] },
    issues: [{ severity: 'major', description: 'Письмо находится в другом месте', quote: 'Письмо в сумке' }],
  } }] });
  expect(screen.getByText('Проверка не завершена')).toBeTruthy();
  expect(screen.getByText('Нужно уточнить, к каким карточкам мира относятся упоминания.')).toBeTruthy();
  expect(screen.getByText('Для событий нужно уточнить время по цитатам.')).toBeTruthy();
  expect(screen.getByText('Письмо в сумке')).toBeTruthy();
  expect(screen.getByText('Что не так:')).toBeTruthy();
  expect(screen.getByText(/Проверяющий не указал безопасный способ исправления/)).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Открыть сцену и её отчёты' }).getAttribute('href')).toBe('/projects/p/scenes/s');
  expect(screen.queryByText('Итоговая проверка пройдена')).toBeNull();
});

it('separates the reviewer problem, exact quotation and suggested action', () => {
  show({ ...base, steps: [{ role: 'final_validate', status: 'FAIL', output: {
    status: 'FAIL', coverage: { not_run: [] }, issues: [{ severity: 'major', message: 'Неясно, где письмо', quote: 'Письмо рядом', suggestion: 'Уточнить место письма' }],
  } }] });
  expect(screen.getByText('Неясно, где письмо')).toBeTruthy();
  expect(screen.getByText('Письмо рядом')).toBeTruthy();
  expect(screen.getByText('Предложение проверяющего:')).toBeTruthy();
  expect(screen.getByText('Уточнить место письма')).toBeTruthy();
});

it('shows which quoted facts require attention while keeping the result incomplete', () => {
  show({ ...base, steps: [{ role: 'final_validate', status: 'INCONCLUSIVE', output: {
    status: 'INCONCLUSIVE', coverage: { not_run: ['ambiguous_or_unknown_entity'], blocked_facts: [
      { fact_id: 'f', subject: 'Тим', predicate: 'location', quote: 'Тим вошёл.', reason: 'ambiguous_or_unknown_entity' },
    ] },
  } }] });
  expect(screen.getByText('Утверждения, которым нужен разбор (1)')).toBeTruthy();
  expect(screen.getByText('Тим вошёл.')).toBeTruthy();
  expect(screen.getByText(/Для некоторых причин может потребоваться дополнительная проверка/)).toBeTruthy();
  expect(screen.queryByText('Итоговая проверка пройдена')).toBeNull();
});

it('does not imply a missing report passed or expose a retry that is not available', () => {
  show(base);
  expect(screen.getByText(/Итоговый этап отсутствует/)).toBeTruthy();
  expect(screen.queryByText(/доступна кнопка «Проверить заново/)).toBeNull();
});

it('warns that an unknown result may have been billed', () => {
  show({ ...base, status: 'unknown_remote_outcome' });
  expect(screen.getByText(/Неизвестно, завершился ли запрос и был ли он тарифицирован/)).toBeTruthy();
  expect(screen.queryByRole('button')).toBeNull();
});

it('explains that a context limit stopped generation before the provider call', () => {
  show({ ...base, status: 'paused_provider', error: 'context_overflow_required' });
  expect(screen.getByText(/на этом этапе запрос на генерацию не отправлен/i)).toBeTruthy();
  expect(screen.queryByText('Итоговая проверка пройдена')).toBeNull();
});

it('explains an incomplete provider response without recommending an automatic retry', () => {
  show({ ...base, status: 'paused_provider', error: 'incomplete' });
  expect(screen.getByText(/Провайдер вернул незавершённый ответ/)).toBeTruthy();
  expect(screen.queryByText(/доступна кнопка «Проверить заново/)).toBeNull();
});

it('explains passing evidence without promising acceptance', () => {
  show({ ...base, status: 'succeeded', steps: [{ role: 'final_validate', status: 'PASS', output: { status: 'PASS', issues: [], coverage: { not_run: [] } } }] });
  expect(screen.getByText('Итоговая проверка пройдена')).toBeTruthy();
  expect(screen.getByText(/Сервер повторно сверит текущую версию и канон/)).toBeTruthy();
});

it('shows triage blockers, warnings and matching canon evidence without offering unsupported decisions', () => {
  show({ ...base, steps: [{ role: 'final_validate', status: 'FAIL', output: {
    status: 'FAIL', coverage: {
      not_run: ['story_event_scope'], blocked_facts: [],
      source_manifest: { world: { states: [
        { id: 'event-1', entity: 'Письмо', predicate: 'holder', value: 'Соня' },
        { id: 'event-2', entity: 'Письмо', predicate: 'holder', value: 'Тим' },
      ] } },
      triage: { version: 'triage-v1', hard_blockers: [
        { source: 'issue', category: 'FORMAL_CANON', severity: 'major', description: 'Владельцы различаются', quote: 'Письмо у Тима', source_ids: ['event-1'] },
        { source: 'missing_check', code: 'story_event_scope' },
      ], soft_warnings: [{ source: 'issue', severity: 'minor', description: 'Возможно, длинная фраза', quote: 'Длинная фраза' }] },
    }, issues: [],
  } }] });
  expect(screen.getByText('Возможное противоречие канону')).toBeTruthy();
  expect(screen.getByText('Письмо у Тима')).toBeTruthy();
  expect(screen.getByText('Письмо · holder · Соня')).toBeTruthy();
  expect(screen.queryByText('Письмо · holder · Тим')).toBeNull();
  expect(screen.getByText('Не удалось подтвердить участников или границы сюжетного события.')).toBeTruthy();
  expect(screen.getByText('Предупреждения, не помеченные как существенные (1)')).toBeTruthy();
  expect(screen.queryByRole('button', { name: /принять|игнорировать/i })).toBeNull();
});

it('shows every substantial finding from older reports, including more than five', () => {
  show({ ...base, steps: [{ role: 'final_validate', status: 'FAIL', output: {
    status: 'FAIL', issues: Array.from({ length: 6 }, (_, index) => ({ severity: 'major', description: `Замечание ${index + 1}` })), coverage: { not_run: [] },
  } }] });
  expect(screen.getByText('Существенные замечания: 6')).toBeTruthy();
  expect(screen.getByText('Замечание 6')).toBeTruthy();
});

it('does not invent a canon value when a conflict has no matching source in the snapshot', () => {
  show({ ...base, steps: [{ role: 'final_validate', status: 'FAIL', output: {
    status: 'FAIL', issues: [{ category: 'FORMAL_CANON', severity: 'major', description: 'Конфликт', quote: 'Письмо у Тима', source_ids: ['unknown'] }],
    coverage: { not_run: [], source_manifest: { world: { states: [{ id: 'other', entity: 'Письмо', value: 'Соня' }] } } },
  } }] });
  expect(screen.getByText(/Само состояние канона в этом отчёте не приведено/)).toBeTruthy();
  expect(screen.queryByText('Письмо · Соня')).toBeNull();
});

it('opens only a matching extraction for review without recording an author decision', () => {
  const onDecision = vi.fn();
  const job: Job = { ...base, steps: [
    { role: 'extractor', status: 'succeeded', target_revision_id: 'rev', extraction: { ids: ['f'], rejected: [] } },
    { role: 'final_validate', status: 'FAIL', output: { status: 'FAIL', revision_id: 'rev',
      coverage: { blocked_facts: [{ fact_id: 'f', subject: 'Тим', quote: 'Тим дома.', reason: 'ambiguous_or_unknown_entity' }] } } },
  ] };
  render(<MemoryRouter><TaskGuidance job={job} currentRevisionId="rev" onDecision={onDecision} /></MemoryRouter>);
  fireEvent.click(screen.getByRole('button', { name: 'Разобрать исправление утверждения' }));
  expect(onDecision).toHaveBeenCalledWith('f', 'correct_assertion');
  fireEvent.click(screen.getByRole('button', { name: 'Разобрать неточное извлечение' }));
  expect(onDecision).toHaveBeenCalledWith('f', 'reject_inaccurate');
  expect(screen.getByText(/Отдельного действия «игнорировать как художественный приём» пока нет/)).toBeTruthy();
});

it('does not offer an extraction decision when the report and extraction revisions differ', () => {
  const onDecision = vi.fn();
  const job: Job = { ...base, steps: [
    { role: 'extractor', status: 'succeeded', target_revision_id: 'old', extraction: { ids: ['f'] } },
    { role: 'final_validate', status: 'FAIL', output: { revision_id: 'new', coverage: { blocked_facts: [{ fact_id: 'f', quote: 'Цитата' }] } } },
  ] };
  render(<MemoryRouter><TaskGuidance job={job} currentRevisionId="new" onDecision={onDecision} /></MemoryRouter>);
  expect(screen.queryByRole('button', { name: 'Разобрать исправление утверждения' })).toBeNull();
  expect(onDecision).not.toHaveBeenCalled();
});

it('marks a changed scene as stale and hides the author-decision shortcut', () => {
  const job: Job = { ...base, steps: [
    { role: 'extractor', status: 'succeeded', target_revision_id: 'old', extraction: { ids: ['f'] } },
    { role: 'final_validate', status: 'FAIL', output: { revision_id: 'old', coverage: { blocked_facts: [{ fact_id: 'f', quote: 'Цитата' }] } } },
  ] };
  render(<MemoryRouter><TaskGuidance job={job} bookId="book" currentRevisionId="new" onDecision={vi.fn()} /></MemoryRouter>);
  expect(screen.getByText(/Текст сцены изменился после проверки/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Разобрать исправление утверждения' })).toBeNull();
  expect(screen.queryByRole('link', { name: 'Подготовить точечную правку' })).toBeNull();
});

it('carries the exact quotation, report revision and comment only in the comparison draft', () => {
  const job: Job = { ...base, steps: [{ role: 'final_validate', status: 'FAIL', output: {
    revision_id: 'rev', status: 'FAIL', issues: [{ severity: 'major', description: 'Проверить место', quote: 'Цитата' }], coverage: {},
  } }] };
  function Target() { const state = useLocation().state as { comparisonDraft: { revision: string; quote: string; comment: string } }; return <p>{JSON.stringify(state.comparisonDraft)}</p>; }
  render(<MemoryRouter initialEntries={['/old']}><Routes>
    <Route path="/old" element={<TaskGuidance job={job} bookId="book" currentRevisionId="rev" />} />
    <Route path="/runs" element={<Target />} />
  </Routes></MemoryRouter>);
  fireEvent.click(screen.getByRole('link', { name: 'Подготовить точечную правку' }));
  expect(screen.getByText(/"revision":"rev","quote":"Цитата","comment":"Проверить место"/)).toBeTruthy();
});

it('does not offer correction or comparison when the current scene revision is unknown', () => {
  const job: Job = { ...base, steps: [
    { role: 'extractor', status: 'succeeded', target_revision_id: 'rev', extraction: { ids: ['f'] } },
    { role: 'final_validate', status: 'FAIL', output: { revision_id: 'rev', coverage: { blocked_facts: [{ fact_id: 'f', quote: 'Цитата' }] } } },
  ] };
  render(<MemoryRouter><TaskGuidance job={job} bookId="book" onDecision={vi.fn()} /></MemoryRouter>);
  expect(screen.queryByRole('button', { name: 'Разобрать исправление утверждения' })).toBeNull();
  expect(screen.queryByRole('link', { name: 'Подготовить точечную правку' })).toBeNull();
});

it('shows recorded reviewer evidence separately without implying consensus or canon acceptance', () => {
  const job: Job = { ...base, steps: [{ role: 'final_validate', status: 'INCONCLUSIVE', output: {
    status: 'INCONCLUSIVE', revision_id: 'r1', coverage: { independent_review: 'INCONCLUSIVE', decision_reviews: {
      continuity_reviewer: [{ decision_id: 'd1', status: 'PASS', quote: 'Тим решил уйти', reason: 'Намерение описано точно' }],
      style_reviewer: [{ decision_id: 'd1', status: 'FAIL', quote: 'Тим решил уйти', reason: 'Действие ещё не произошло' }],
    } },
  } }] };
  show(job);
  expect(screen.getByText(/Разные фактические модели проверяющих или другие условия проверки не подтверждены/)).toBeTruthy();
  expect(screen.getByText('Оценка роли: подтверждает.')).toBeTruthy();
  expect(screen.getByText('Оценка роли: возражает.')).toBeTruthy();
  expect(screen.getAllByText('Тим решил уйти')).toHaveLength(2);
  expect(screen.getByText(/Действие ещё не произошло/)).toBeTruthy();
  expect(screen.getByText(/Сами оценки не вносят факты в канон/)).toBeTruthy();
  expect(screen.queryByRole('button', {name:/принять|игнорировать/i})).toBeNull();
});

it('distinguishes confirmed identity from missing assessments and does not invent a verdict', () => {
  show({ ...base, steps: [{ role:'final_validate', status:'FAIL', output:{ status:'FAIL', coverage:{
    independent_review:'PASS', decision_reviews:{ continuity_reviewer:[{ status:'SOMETHING_ELSE' }] },
  } } }] });
  expect(screen.getByText(/Сервер подтвердил разные фактические модели проверяющих и условия проверки/)).toBeTruthy();
  expect(screen.getByText('Оценка роли: нет распознанного результата.')).toBeTruthy();
  expect(screen.getByText('Цитата не сохранена.')).toBeTruthy();
  expect(screen.getByText('Оценки этой роли в отчёте отсутствуют.')).toBeTruthy();
});
