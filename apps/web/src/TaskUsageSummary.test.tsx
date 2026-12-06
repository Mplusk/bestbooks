// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import type { Job } from './api';
import { TaskUsageSummary } from './TaskUsageSummary';

afterEach(cleanup);
const job: Job = { id: 'j', kind: 'review', created_at: '2026-01-01', status: 'succeeded', stage: 'done', error: null };

it('shows provider totals and a cache rate only for calls with both values', () => {
  render(<TaskUsageSummary job={{ ...job, usage_summary: { calls: [
    {provider:'ollama', transport:'provider', input_tokens:100, output_tokens:10, cached_input_tokens:25},
    {provider:'ollama', transport:'provider', input_tokens:100, output_tokens:null, cached_input_tokens:null},
    {provider:'ollama', transport:'test', input_tokens:900, output_tokens:900, cached_input_tokens:900},
    {provider:'deepseek', transport:'unknown', input_tokens:1000, output_tokens:1000, cached_input_tokens:1000},
  ] } }} />);
  expect(screen.getByText('Входные токены: 200 (показания для 2 из 2 сохранённых этапов).')).toBeTruthy();
  expect(screen.getByText('Выходные токены: 10 (показания для 1 из 2 сохранённых этапов).')).toBeTruthy();
  expect(screen.getByText('Кэш: 25 из 100 входных токенов (25.0%); показания для 1 из 2 сохранённых этапов.')).toBeTruthy();
  expect(screen.getByText(/Тестовые ответы \(1\)/)).toBeTruthy();
  expect(screen.getByText(/Этапы с неподтверждённым способом обращения: 1/)).toBeTruthy();
  expect(screen.getByText(/Стоимость и экономия в деньгах недоступны/)).toBeTruthy();
  expect(screen.getByText(/Один сохранённый этап может включать несколько сетевых попыток/)).toBeTruthy();
});

it('does not present absent or impossible cache counters as zero', () => {
  render(<TaskUsageSummary job={{ ...job, usage_summary: { calls: [
    {provider:'ollama', transport:'provider', input_tokens:10, output_tokens:null, cached_input_tokens:11},
  ] } }} />);
  expect(screen.getByText('Выходные токены: нет достоверных данных.')).toBeTruthy();
  expect(screen.getByText('Кэш: нет достоверных данных.')).toBeTruthy();
});

it('does not infer spending when the server has no usage summary', () => {
  render(<TaskUsageSummary job={job} />);
  expect(screen.getByText('Нет сохранённых данных от провайдеров.')).toBeTruthy();
  expect(screen.getByText(/Стоимость и экономия в деньгах недоступны/)).toBeTruthy();
});
