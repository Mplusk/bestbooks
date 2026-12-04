// @vitest-environment jsdom
import { afterEach, expect, it } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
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
