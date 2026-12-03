// @vitest-environment jsdom
import {afterEach, expect, it} from 'vitest';
import {cleanup, render, screen} from '@testing-library/react';
import {ChapterResult} from './ChapterQuality';

afterEach(cleanup);
it('keeps an old score historical and shows both transition quotes', () => {
  render(<ChapterResult title="Дорога" row={{
    id:'audit',current:false,status:'FAIL',created_at:'2026-12-03',provider:'fixture',model:'test',
    revisions:[{scene_id:'s',title:'Утро',revision_id:'a',locked:false},{scene_id:'t',title:'Вечер',revision_id:'b',locked:false}],
    report:{quality:{scores:{},thresholds:{},minimum:90,total:98,blockers:['transition:1'],not_applicable:{},evidence:[]},
      output:{transitions:[{left_quote:'Он остался.',right_quote:'Он ушёл.',reason:'Пропущено решение',status:'FAIL'}]}}
  }}/>);
  expect(screen.getByText(/Историческая оценка/)).toBeTruthy();
  expect(screen.getByText(/Утро → Вечер/)).toBeTruthy();
  expect(screen.getByText('Пропущено решение')).toBeTruthy();
  expect(screen.getByText('Он остался.')).toBeTruthy();
  expect(screen.getByText('Он ушёл.')).toBeTruthy();
});
