// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen} from '@testing-library/react';
import {ChapterResult} from './ChapterQuality';

afterEach(cleanup);
it('does not present an old pass as a confirmed blind review of the chapter', () => {
  render(<ChapterResult title="Дорога" row={{id:'old', current:true, status:'PASS', created_at:'2026-12-03', provider:'fixture', model:'test', revisions:[]}}/>);
  expect(screen.getByText('Проверка не подтверждена для допуска')).toBeTruthy();
  expect(screen.getByText(/Совпадение текста не подтверждает независимую слепую проверку/)).toBeTruthy();
});
it('keeps an old score historical and shows both transition quotes', () => {
  render(<ChapterResult title="Дорога" row={{
    id:'audit',current:false,status:'FAIL',created_at:'2026-12-03',provider:'fixture',model:'test',
    revisions:[{scene_id:'s',title:'Утро',revision_id:'a',locked:false},{scene_id:'t',title:'Вечер',revision_id:'b',locked:false}],
    report:{quality:{scores:{},thresholds:{},minimum:90,total:98,blockers:['transition:1'],not_applicable:{},evidence:[]},
      output:{transitions:[{left_quote:'Он остался.',right_quote:'Он ушёл.',reason:'Пропущено решение',status:'FAIL'}]}}
  }}/>);
  expect(screen.getByText(/Историческая оценка/)).toBeTruthy();
  expect(screen.getByText(/100 означает, что вычетов нет/)).toBeTruthy();
  expect(screen.getByText(/Утро → Вечер/)).toBeTruthy();
  expect(screen.getByText('Пропущено решение')).toBeTruthy();
  expect(screen.getByText('Он остался.')).toBeTruthy();
  expect(screen.getByText('Он ушёл.')).toBeTruthy();
});
it('shows the independent second assessment separately', () => {
  render(<ChapterResult title="Дорога" row={{ id:'a',current:true,status:'FAIL',created_at:'2026-12-03',provider:'one',model:'one',revisions:[],
    primary_status:'PASS', verification_status:'FAIL', verification_report:{quality:{total:80,blockers:['Нарушена логика'],evidence:[]}} }} />);
  expect(screen.getByText(/Первая оценка: Проверка пройдена/)).toBeTruthy();
  fireEvent.click(screen.getByText('Результат второй модели'));
  expect(screen.getByText('Оценка главы: 80 из 100.')).toBeTruthy();
  expect(screen.getByText('Нарушена логика')).toBeTruthy();
});
it('offers a separate review and keeps the original finding visible after admission', () => {
  const review = vi.fn();
  render(<ChapterResult title="Дорога" onReview={review} row={{
    id:'a',current:true,status:'FAIL',admission_confirmed:true,audit_phase:'complete',created_at:'2026-12-03',provider:'one',model:'one',revisions:[],
    report:{output:{findings:[{}]}},
    finding_reviews:[{id:'r',side:'verification',status:'succeeded',current:true,model:'other',provider:'ollama',
      result:{transport:'provider',output:{decisions:[{verdict:'UNSUPPORTED',source_quote:'— Тогда?',reason:'Новая реплика после точки.'}]}}}]
  }}/>);
  expect(screen.getByText('Проверка подтверждена после разбора замечаний')).toBeTruthy();
  fireEvent.click(screen.getByRole('button',{name:'Перепроверить замечания первой модели'}));
  expect(review).toHaveBeenCalledWith('primary');
  fireEvent.click(screen.getByText(/Разбор замечаний второй модели/));
  expect(screen.getByText('Замечание не подтвердилось')).toBeTruthy();
  expect(screen.getByText('Новая реплика после точки.')).toBeTruthy();
});
