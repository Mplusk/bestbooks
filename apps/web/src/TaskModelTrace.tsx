import type { Job } from './api';
import { specialistRoles } from './specialistRoles';
import './TaskModelTrace.css';

const stageNames: Record<string, string> = {
  ...specialistRoles,
  writer: 'Черновик', editor: 'Редактура', extractor: 'Извлечение фактов',
  continuity_reviewer: 'Проверка канона', style_reviewer: 'Проверка стиля',
  regression_previous: 'Сравнение с предыдущей версией', regression_original: 'Сравнение с исходной версией',
  quality: 'Литературная оценка', quality_verifier: 'Независимая литературная проверка',
  planner: 'План', architect: 'Концепция', summarizer: 'Краткое содержание',
  proposal_reviewer: 'Проверка предложения', series_auditor: 'Аудит серии',
};
const providerNames: Record<string, string> = { openai: 'OpenAI', gemini: 'Gemini', deepseek: 'DeepSeek', gigachat: 'GigaChat', ollama: 'Ollama Cloud' };
const name = (model: string | null | undefined, provider?: string) =>
  model ? [provider && (providerNames[provider] || provider), model].filter(Boolean).join(' · ') : 'Нет данных';
const normalize = (id: string) => id.trim().toLowerCase().replace(/^models\//, '');
const tokenCount = (value: unknown) => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;
const finishReasons: Record<string, string> = {
  length: 'Достигнут предел ответа или контекста.',
  content_filter: 'Ответ остановлен фильтром провайдера.',
  tool_calls: 'Модель запросила вызов инструмента; проверка не завершена.',
  insufficient_system_resource: 'Провайдер прервал запрос из-за нехватки ресурсов.',
  aborted: 'Провайдер прервал генерацию.',
  unknown: 'Провайдер не сообщил распознаваемую причину.',
};

type Step = NonNullable<Job['steps']>[number];
type Binding = NonNullable<NonNullable<Job['routing_snapshot']>['bindings']>[string];

function evidence(step: Step, plan?: Binding) {
  const requested = step.fallback_index == null ? plan : plan?.fallbacks?.[step.fallback_index];
  if (step.status === 'model_version_changed') return { tone: 'warning', title: 'Версия изменилась', mismatch: true };
  if (requested && ((step.model && normalize(requested.model) !== normalize(step.model))
    || (step.provider && requested.provider && step.provider !== requested.provider))) {
    return { tone: 'warning', title: 'Запрос отличается от назначения', mismatch: true };
  }
  if (!step.actual_model?.trim()) return { tone: 'warning', title: 'Фактическая модель неизвестна' };
  if (step.status === 'reused') return { tone: 'neutral', title: 'Использован прежний ответ' };
  if (step.error || !['succeeded', 'reused'].includes(step.status)) {
    return { tone: 'warning', title: 'Ответ получен, этап не завершён' };
  }
  if (requested?.resolved_model && normalize(requested.resolved_model) !== normalize(step.actual_model)) {
    return { tone: 'warning', title: 'Версия отличается от ожидаемой', mismatch: true };
  }
  if (step.model && normalize(step.model) === normalize(step.actual_model)) {
    return { tone: 'positive', title: 'Модель подтверждена ответом' };
  }
  if (requested?.resolved_model && normalize(requested.resolved_model) === normalize(step.actual_model)) {
    return { tone: 'positive', title: 'Ожидаемая версия подтверждена' };
  }
  return { tone: 'neutral', title: 'Провайдер сообщил другой идентификатор', mismatch: true };
}

export function TaskModelTrace({ job }: { job: Job }) {
  const plans = job.routing_snapshot?.bindings ?? {};
  const steps = (job.steps ?? []).filter((step) => step.model || step.actual_model);
  const sequence = job.routing_snapshot?.sequence ?? [];
  const planned = sequence.map((role, stage) => ({ role, stage, plan: plans[role], attempts: [] as Step[] }));
  for (const step of steps) {
    const row = step.stage_index == null
      ? planned.filter((p) => p.role === step.role)
      : planned.filter((p) => p.stage === step.stage_index && p.role === step.role);
    if (row.length === 1) row[0].attempts.push(step);
    else planned.push({ role: step.role, stage: step.stage_index ?? planned.length, plan: plans[step.role], attempts: [step] });
  }
  const rows = planned.filter(({ plan, attempts }) => plan || attempts.length);
  if (!rows.length) return <p className="task-model-trace">Нет сохранённых сведений о моделях в этой задаче.</p>;
  const statistics = rows.flatMap(({ plan, attempts }) => attempts.map((step) => evidence(step, plan)));
  const received = steps.filter((step) => step.actual_model?.trim()).length;
  const unknown = steps.length - received;
  const fallback = steps.filter((step) => step.fallback_index != null).length;
  const mismatch = statistics.filter((outcome) => outcome.mismatch).length;
  const summary = [
    job.status === 'unknown_remote_outcome' && 'Результат запроса неизвестен',
    steps.length ? `Модель в ответе ${received} из ${steps.length}` : `Этапов по плану ${rows.length}`,
    unknown > 0 && `Без данных ${unknown}`,
    fallback > 0 && `Резервных попыток ${fallback}`,
    mismatch > 0 && `Других идентификаторов ${mismatch}`,
  ].filter(Boolean).join(' · ');

  return <section className="task-model-trace" aria-label="Модели в задаче">
    <details>
    <summary><strong>Модели в задаче</strong> <span>{summary}</span></summary>
    <ol>
      {rows.map(({ role, stage, plan, attempts }, index) => <li key={index}>
        <h4>{stageNames[role] ?? role}</h4>
        {plan && <p className="task-model-plan"><span>Назначено</span> {name(plan.model, plan.provider)}
          {plan.resolved_model && normalize(plan.resolved_model) !== normalize(plan.model) && <small> · ожидаемая версия {plan.resolved_model}</small>}
        </p>}
        {!!plan?.fallbacks?.length && <ul className="task-model-fallbacks" aria-label="Резервные назначения">
          {plan.fallbacks.map((backup, index) => <li key={index}><span>Резерв {index + 1} по плану</span> {name(backup.model, backup.provider)}
            {backup.resolved_model && normalize(backup.resolved_model) !== normalize(backup.model) && <small> · ожидаемая версия {backup.resolved_model}</small>}
          </li>)}
        </ul>}
        {!attempts.length && <p className="task-model-plan">{job.status === 'unknown_remote_outcome' && job.stage === role
          && (job.completed_steps == null || job.completed_steps === stage)
          ? 'Результат запроса неизвестен'
          : 'Ответ пока не зафиксирован'}</p>}
        {attempts.map((step, attempt) => {
          const outcome = evidence(step, plan);
          const input = tokenCount(step.usage?.prompt_tokens);
          const reportedCached = tokenCount(step.usage?.prompt_tokens_details?.cached_tokens ?? step.usage?.prompt_cache_hit_tokens);
          const cached = reportedCached != null && (input == null || reportedCached <= input) ? reportedCached : null;
          return <div key={attempt} className="task-model-attempt">
            <div className="task-model-meta">
              <span className="task-model-state" data-tone={outcome.tone}>{outcome.title}</span>
              {step.fallback_index != null && <span className="task-model-state" data-tone="neutral">Резерв {step.fallback_index + 1}</span>}
              {step.transport === 'test' && <span className="task-model-state" data-tone="neutral">Тестовый транспорт</span>}
              {step.advisory && <span className="task-model-state" data-tone="neutral">Наблюдение специалиста · не является итоговой проверкой</span>}
            </div>
            <dl>
              <div><dt>Запрошено</dt><dd>{name(step.model, step.provider)}</dd></div>
              <div><dt>В ответе</dt><dd>{name(step.actual_model, step.provider)}</dd></div>
            </dl>
            {step.requested_output_limit != null && <p>Предел ответа в запросе · {step.requested_output_limit} токенов</p>}
            {step.provider_finish_reason && <p>Причина завершения: {finishReasons[step.provider_finish_reason] || finishReasons.unknown}</p>}
            {cached != null && <p>Провайдер сообщил о кэше: {cached} входных токенов{input != null ? ` из ${input}` : ''}. Это фактические данные ответа, экономия зависит от тарифа.</p>}
            {step.voice_precheck?.observations && <details><summary>Предварительные наблюдения о тексте</summary>
              <p>{step.voice_precheck.observations.limitations || 'Наблюдения не являются ошибками; приёмы могут быть намеренными.'}</p>
              <p>Предложений: {step.voice_precheck.observations.sentence_count ?? '—'}; длинных предложений: {step.voice_precheck.observations.long_sentences?.length ?? 0}.</p>
              {!!step.voice_precheck.observations.possible_cliches?.length && <p>Возможные штампы: {step.voice_precheck.observations.possible_cliches.map(x=>x.phrase).join(', ')}.</p>}
              {!!step.voice_precheck.observations.adjacent_sentence_repetitions?.length && <p>Повторы в соседних предложениях: {step.voice_precheck.observations.adjacent_sentence_repetitions.map(x=>x.word).join(', ')}.</p>}
              {!!step.voice_precheck.observations.adjacent_repeated_words?.length && <p>Слова подряд: {step.voice_precheck.observations.adjacent_repeated_words.map(x=>x.text).join(', ')}.</p>}
            </details>}
            {step.usage?.completion_tokens != null && <p>Выходных токенов: {step.usage.completion_tokens}
              {step.usage.completion_tokens_details?.reasoning_tokens != null &&
                `, из них рассуждение: ${step.usage.completion_tokens_details.reasoning_tokens}`}.</p>}
          </div>;
        })}
      </li>)}
    </ol>
    </details>
  </section>;
}
