import type { Job } from './api';

type UsageCall = { provider: string | null; transport: 'provider' | 'test' | 'unknown';
  input_tokens: number | null; output_tokens: number | null; cached_input_tokens: number | null };
type UsageJob = Job & { usage_summary?: { calls: UsageCall[] } };
const count = (value: unknown) => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;
const safeAdd = (a: number, b: number) => Number.isSafeInteger(a + b) ? a + b : null;
const names: Record<string, string> = { openai: 'OpenAI', gemini: 'Gemini', deepseek: 'DeepSeek', gigachat: 'GigaChat', ollama: 'Ollama Cloud' };

type Totals = { provider: string; calls: number; inputs: number | null; inputKnown: number;
  outputs: number | null; outputKnown: number; cached: number | null; cachedInputs: number | null; cacheKnown: number };

function summarize(calls: UsageCall[]): Totals[] {
  const grouped = new Map<string, Totals>();
  for (const call of calls) {
    if (call.transport !== 'provider') continue;
    const provider = call.provider?.trim() || 'unknown';
    const row = grouped.get(provider) ?? { provider, calls: 0, inputs: 0, inputKnown: 0,
      outputs: 0, outputKnown: 0, cached: 0, cachedInputs: 0, cacheKnown: 0 };
    row.calls++;
    const input = count(call.input_tokens);
    const output = count(call.output_tokens);
    const cached = count(call.cached_input_tokens);
    if (input !== null) { row.inputKnown++; row.inputs = row.inputs === null ? null : safeAdd(row.inputs, input); }
    if (output !== null) { row.outputKnown++; row.outputs = row.outputs === null ? null : safeAdd(row.outputs, output); }
    if (input !== null && cached !== null && cached <= input) {
      row.cacheKnown++;
      row.cached = row.cached === null ? null : safeAdd(row.cached, cached);
      row.cachedInputs = row.cachedInputs === null ? null : safeAdd(row.cachedInputs, input);
    }
    grouped.set(provider, row);
  }
  return [...grouped.values()];
}

const total = (value: number | null, known: number, calls: number) =>
  known && value !== null ? `${value.toLocaleString('ru-RU')} (показания для ${known} из ${calls} сохранённых этапов)` : 'нет достоверных данных';

export function TaskUsageSummary({ job }: { job: UsageJob }) {
  const calls = job.usage_summary?.calls ?? [];
  const rows = summarize(calls);
  const tests = calls.filter(call => call.transport === 'test').length;
  const unknown = calls.filter(call => call.transport === 'unknown').length;
  return <section aria-label="Расход и кэш задачи" className="task-model-trace">
    <details>
      <summary><strong>Расход и кэш задачи</strong></summary>
      <p>Показаны только сведения провайдеров, сохранённые в этой задаче. Пропущенные данные и неизвестные результаты могут означать дополнительные расходы.</p>
      <p>Один сохранённый этап может включать несколько сетевых попыток. Показания отдельных попыток могут отсутствовать, поэтому сумма не гарантирует полный учёт запросов или стоимости.</p>
      {!rows.length ? <p>Нет сохранённых данных от провайдеров.</p> : <ul>
        {rows.map(row => <li key={row.provider}>
          <strong>{names[row.provider] || (row.provider === 'unknown' ? 'Провайдер не указан' : row.provider)}</strong>
          <p>Входные токены: {total(row.inputs, row.inputKnown, row.calls)}.</p>
          <p>Выходные токены: {total(row.outputs, row.outputKnown, row.calls)}.</p>
          <p>Кэш: {row.cacheKnown > 0 && row.cached !== null && row.cachedInputs !== null
            ? `${row.cached.toLocaleString('ru-RU')} из ${row.cachedInputs.toLocaleString('ru-RU')} входных токенов${row.cachedInputs > 0 ? ` (${(100 * row.cached / row.cachedInputs).toFixed(1)}%)` : ''}; показания для ${row.cacheKnown} из ${row.calls} сохранённых этапов`
            : 'нет достоверных данных'}.</p>
        </li>)}
      </ul>}
      {tests > 0 && <p>Тестовые ответы ({tests}) не включены в расход этой задачи.</p>}
      <p>Повторно использованные ответы не считаются новыми вызовами.</p>
      {unknown > 0 && <p>Этапы с неподтверждённым способом обращения: {unknown}; они не включены в сводку.</p>}
      <p>Стоимость и экономия в деньгах недоступны: подтверждённые тарифы и суммы провайдера здесь не сохранены. Доля кэша рассчитана только по ответам, где сообщены оба значения.</p>
    </details>
  </section>;
}
