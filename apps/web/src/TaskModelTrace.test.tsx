// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import type { Job } from './api';
import { TaskModelTrace } from './TaskModelTrace';

afterEach(cleanup);

const job: Job = {
  id: 'job', kind: 'review', created_at: '2026-01-01', status: 'succeeded', stage: 'done', error: null,
  routing_snapshot: { sequence: ['extractor'], bindings: {
    extractor: { model: 'selected', provider: 'openai', resolved_model: 'selected-v1',
      fallbacks: [{ model: 'models/critic', provider: 'gemini', resolved_model: 'critic-v2' }] },
  } },
};

it('distinguishes the immutable assignment, backup attempt and response identity', () => {
  render(<TaskModelTrace job={{ ...job, steps: [
    { role: 'extractor', status: 'failed', model: 'selected', provider: 'openai', error: 'model_unavailable', stage_index: 0 },
    { role: 'extractor', status: 'succeeded', model: 'models/critic', provider: 'gemini', actual_model: 'critic-v2', fallback_index: 0, stage_index: 0, transport: 'test' },
  ] }} />);
  const trace = within(screen.getByRole('region', { name: 'Модели в задаче' }));
  expect(trace.getByText(/Резервных попыток 1/)).toBeTruthy();
  fireEvent.click(trace.getByText('Модели в задаче'));
  expect(trace.getByText('Назначено').parentElement?.textContent).toContain('OpenAI · selected');
  expect(trace.getByText('Резерв 1')).toBeTruthy();
  expect(trace.getByText('Резерв 1 по плану').parentElement?.textContent).toContain('Gemini · models/critic');
  expect(trace.getByText('Gemini · critic-v2')).toBeTruthy();
  expect(trace.getByText('Ожидаемая версия подтверждена')).toBeTruthy();
  expect(trace.getByText('Тестовый транспорт')).toBeTruthy();
});

it('displays the returned version when a provider switched to an unexpected model', () => {
  render(<TaskModelTrace job={{ ...job, steps: [
    { role: 'extractor', status: 'model_version_changed', model: 'selected', provider: 'openai', actual_model: 'different-version', stage_index: 0 },
  ] }} />);
  expect(screen.getByText('OpenAI · different-version')).toBeTruthy();
  expect(screen.getByText('Версия изменилась')).toBeTruthy();
  expect(screen.queryByText(/версия подтверждена/i)).toBeNull();
});

it('leaves the actual model unconfirmed when the provider did not identify it', () => {
  render(<TaskModelTrace job={{ ...job, steps: [
    { role: 'extractor', status: 'succeeded', model: 'selected', provider: 'openai', stage_index: 0 },
  ] }} />);
  expect(screen.getByText('Фактическая модель неизвестна')).toBeTruthy();
  expect(screen.getByText('Нет данных')).toBeTruthy();
});

it('does not present a task interrupted before receipt as a confirmed model response', () => {
  render(<TaskModelTrace job={{ ...job, status: 'unknown_remote_outcome', stage: 'extractor' }} />);
  expect(screen.getByText(/Этапов по плану 1/).textContent).toContain('Результат запроса неизвестен');
  fireEvent.click(screen.getByText('Модели в задаче'));
  expect(screen.getByText('Назначено').parentElement?.textContent).toContain('selected');
  expect(screen.queryByText('В ответе')).toBeNull();
});

it('explains a completed but incomplete provider response without treating it as success', () => {
  render(<TaskModelTrace job={{ ...job, status: 'paused_provider', error: 'incomplete',
    routing_snapshot: { sequence: ['extractor'], bindings: { extractor: { model: 'deepseek-flash', provider: 'deepseek' } } }, steps: [
    { role: 'extractor', status: 'failed', error: 'incomplete', model: 'deepseek-flash', provider: 'deepseek',
      actual_model: 'deepseek-flash', stage_index: 0, transport: 'test', provider_finish_reason: 'length',
      usage: { completion_tokens: 8000, completion_tokens_details: { reasoning_tokens: 7900 } } },
  ] }} />);
  expect(screen.getByText('Ответ получен, этап не завершён')).toBeTruthy();
  expect(screen.getByText(/Достигнут предел ответа или контекста/)).toBeTruthy();
  expect(screen.getByText(/рассуждение: 7900/)).toBeTruthy();
  expect(screen.queryByText('Модель подтверждена ответом')).toBeNull();
});

it('shows only cache hits reported by the provider, including a zero hit', () => {
  render(<TaskModelTrace job={{ ...job, steps: [{ role:'extractor', status:'succeeded',
    model:'m', actual_model:'m', provider:'ollama', usage:{prompt_tokens:120, prompt_tokens_details:{cached_tokens:0}} }] }} />);
  fireEvent.click(screen.getByText('Модели в задаче'));
  expect(screen.getByText(/о кэше: 0 входных токенов из 120/)).toBeTruthy();
  cleanup();
  render(<TaskModelTrace job={{ ...job, steps: [{ role:'extractor', status:'succeeded', model:'m', actual_model:'m', provider:'ollama' }] }} />);
  fireEvent.click(screen.getByText('Модели в задаче'));
  expect(screen.queryByText(/Провайдер сообщил о кэше/)).toBeNull();
  cleanup();
  render(<TaskModelTrace job={{ ...job, steps: [{ role:'extractor', status:'succeeded', model:'m', actual_model:'m', provider:'ollama',
    usage:{prompt_tokens:120, prompt_tokens_details:{cached_tokens:121}} }] }} />);
  fireEvent.click(screen.getByText('Модели в задаче'));
  expect(screen.queryByText(/Провайдер сообщил о кэше/)).toBeNull();
});

it('shows deterministic voice signals as observations rather than errors', () => {
  render(<TaskModelTrace job={{ ...job, steps: [{ role:'extractor', status:'succeeded', model:'m', actual_model:'m', provider:'ollama',
    voice_precheck:{observations:{sentence_count:2, long_sentences:[], possible_cliches:[{phrase:'как по волшебству'}],
      adjacent_sentence_repetitions:[{word:'письмо'}], limitations:'Повтор может быть намеренным.'}} }] }} />);
  fireEvent.click(screen.getByText('Модели в задаче'));
  fireEvent.click(screen.getByText('Предварительные наблюдения о тексте'));
  expect(screen.getByText('Повтор может быть намеренным.')).toBeTruthy();
  expect(screen.getByText(/Возможные штампы: как по волшебству/)).toBeTruthy();
  expect(screen.getByText(/Повторы в соседних предложениях: письмо/)).toBeTruthy();
});

it('labels advisory specialist output without calling it a verdict', () => {
  render(<TaskModelTrace job={{ ...job, steps: [{ role:'plot_expert', status:'succeeded',
    model:'glm-5.3', actual_model:'glm-5.3', provider:'ollama', advisory:true }] }} />);
  expect(screen.getByText('Наблюдение специалиста · не является итоговой проверкой')).toBeTruthy();
});
