import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { api } from './api';
import { specialistRoles } from './specialistRoles';
import './TaskStageGraph.css';
import { useState } from 'react';
import { ShadowDagPhases } from './ShadowDagPhases';
import { ReviewCheckpointResume } from './ReviewCheckpointResume';
import { ReviewStageSelection } from './ReviewStageSelection';

type SavedResult = { source: string; origin_run_id: string | null; transport: string;
  provider: string | null; actual_model: string | null };
type Checkpoint = { last_status: string; transport: string; provider: string | null; actual_model: string | null;
  revision_id: string | null; result_revision_id: string | null; quote_rejections: number; regression_status: string | null };
type EditCycle = { number: number; state: string; editor_index: number | null; decision_index: number | null };
type Stage = { index: number; role: string | null; sequence_predecessor: number | null;
  state: string; record_count: number; result: SavedResult | null; checkpoint?: Checkpoint | null };
type StageGraph = { run_id: string; run_status: string; sequence_source: string; current_index: number | null;
  stage_count: number; stages: Stage[]; unindexed_record_count: number; limitations: string[]; execution_graph?: unknown };
const object = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const nullableString = (v: unknown) => v === null || typeof v === 'string';
const count = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0;
const isCheckpoint = (v: unknown): v is Checkpoint => object(v) && typeof v.last_status === 'string'
  && typeof v.transport === 'string' && nullableString(v.actual_model) && nullableString(v.provider)
  && nullableString(v.revision_id) && nullableString(v.result_revision_id) && count(v.quote_rejections)
  && nullableString(v.regression_status);
const isGraph = (v: unknown, runId: string): v is StageGraph => {
  if (!object(v) || v.run_id !== runId || typeof v.run_status !== 'string' || typeof v.sequence_source !== 'string'
    || !(v.current_index === null || count(v.current_index)) || !count(v.stage_count)
    || !count(v.unindexed_record_count) || !Array.isArray(v.limitations)
    || !v.limitations.every((x: unknown) => typeof x === 'string') || !Array.isArray(v.stages)
    || v.stage_count !== v.stages.length) return false;
  return v.stages.every((s: unknown, i: number) => object(s) && s.index === i && nullableString(s.role)
    && (s.sequence_predecessor === null || count(s.sequence_predecessor)) && typeof s.state === 'string'
    && (s.checkpoint == null || isCheckpoint(s.checkpoint))
    && count(s.record_count) && (s.result === null || (object(s.result) && typeof s.result.source === 'string'
      && nullableString(s.result.origin_run_id) && typeof s.result.transport === 'string'
      && nullableString(s.result.provider) && nullableString(s.result.actual_model))));
};
const roles: Record<string, string> = {
  ...specialistRoles, writer: 'Написание сцены', editor: 'Точечная редактура', extractor: 'Извлечение фактов',
  scene_local_preflight: 'Локальная проверка текста',
  continuity_reviewer: 'Проверка канона', style_reviewer: 'Проверка стиля', quality: 'Литературная оценка',
  quality_verifier: 'Независимая литературная проверка', regression_previous: 'Сравнение с предыдущей версией',
  regression_original: 'Сравнение с исходной версией', final_validate: 'Итоговая проверка',
  architect: 'Концепция', planner: 'План', summarizer: 'Краткое содержание', proposal_reviewer: 'Проверка предложения',
};
const states: Record<string, string> = {
  recorded: 'Результат записан', running: 'Выполняется', waiting_retry: 'Ожидает повтора', paused: 'Приостановлен',
  queued: 'В очереди', stopped: 'Остановлен', unknown_outcome: 'Исход неизвестен', unknown: 'Состояние неизвестно',
  waiting: 'Ожидает',
};
const attemptStates = new Map([
  ['succeeded', 'Результат сохранён'],
  ['reused', 'Использован сохранённый результат'],
  ['failed', 'Попытка завершилась ошибкой'],
  ['deferred', 'Результат отложен'],
  ['provisional', 'Предварительный результат'],
  ['invalid_quote', 'Цитата отклонена'],
  ['model_version_changed', 'Версия модели изменилась'],
  ['checkpoint_invalid', 'Контрольная точка не подтверждена'],
  ['incomplete', 'Проверка неполная'],
]);
const regressionStates = new Map([
  ['PENDING', 'Ожидается следующий этап сравнения.'],
  ['PASS', 'Правка прошла сравнение.'],
  ['REJECT', 'Правка отклонена.'],
  ['REVIEW', 'Правку нужно разобрать.'],
]);
const cycleStates = new Map([
  ['scheduled', 'Включён в маршрут задачи'],
  ['conditional', 'Возможен при выполнении условий'],
  ['not_scheduled', 'Маршрут завершён без этого цикла'],
  ['outside_plan', 'Защищённый цикл вне сохранённого плана'],
  ['budget_exhausted', 'Лимит редакторских попыток исчерпан'],
]);
const isEditCycle = (cycle: unknown): cycle is EditCycle => object(cycle) && count(cycle.number) && cycle.number > 0
  && typeof cycle.state === 'string' && cycleStates.has(cycle.state)
  && (cycle.editor_index === null || count(cycle.editor_index))
  && (cycle.decision_index === null || count(cycle.decision_index));
const styleAssessments: Record<string, string> = {
  CONSISTENT: 'Выводы стилиста подтверждены.',
  CONFLICT: 'Проверяющий нашёл расхождение с выводами стилиста.',
  INCONCLUSIVE: 'Для вывода недостаточно данных.',
};
const requirements = new Map([
  ['source_current', 'Нужна актуальная версия сцены.'],
  ['current_local_preflight', 'Нужен сохранённый локальный анализ этой версии.'],
  ['accepted_extraction_current', 'Нужны результаты извлечения без отклонённых цитат.'],
  ['continuity_result_current', 'Нужен отчёт о каноне для этой версии.'],
  ['writer_revision_current', 'Нужна версия, сохранённая после написания сцены.'],
  ['quality_result_current', 'Нужна литературная оценка этой версии.'],
  ['quality_verifier_current', 'Нужна независимая оценка замечаний к этой версии.'],
  ['editor_pending', 'Нужен сохранённый кандидат на редактуру.'],
  ['regression_pending', 'Нужен результат сравнения с предыдущей версией.'],
  ['regression_pass_revision_current', 'Правка должна пройти сравнение и сохраниться отдельной версией.'],
  ['stage_result_current', 'Нужен сохранённый результат предыдущего этапа для этой версии.'],
  ['current_style_result', 'Нужен отчёт о стиле для этой версии.'],
  ['current_independent_quality_result', 'Нужна независимая литературная проверка текущей версии.'],
]);

const stageRoute = (value: unknown) => Array.isArray(value) && value.length > 0 && value.every(
  role => typeof role === 'string' && Object.hasOwn(roles, role),
) ? value.map(role => roles[role]).join(' → ') : null;

export function TaskStageGraph({ runId, continuationAnchor }: { runId: string; continuationAnchor?: string }) {
  const [showPhases,setShowPhases]=useState(false);
  const q = useQuery({ queryKey: ['job-stage-graph', runId], enabled: !!runId, retry: false,
    queryFn: () => api<unknown>('/jobs/' + encodeURIComponent(runId) + '/stage-graph'), refetchInterval: 5000 });
  const graph = isGraph(q.data, runId) ? q.data : null;
  const execution = graph && object(graph.execution_graph) ? graph.execution_graph : null;
  const frozenPlan = execution?.plan_version === 'scene-execution-dag-v3';
  const editBranch = frozenPlan && object(execution?.edit_branch) ? execution.edit_branch : null;
  const editRoute = stageRoute(editBranch?.stages);
  const repeatRoute = stageRoute(editBranch?.retry_stages);
  const editCycles = Array.isArray(execution?.edit_cycles) ? execution.edit_cycles.filter(isEditCycle) : [];
  const nodes: Record<string, unknown>[] = execution && Array.isArray(execution.nodes)
    ? execution.nodes.filter(object) : [];
  const currentStage = nodes.find(node => node.type === 'stage' && node.index === graph?.current_index);
  const currentRequirement = typeof currentStage?.transition === 'string' ? requirements.get(currentStage.transition) : undefined;
  const finalChecks = nodes.filter(node => node.type === 'server_validation');
  const styleConfirmation = nodes.find(node => node.type === 'style_confirmation');
  const styleModel = object(styleConfirmation?.model_result) ? styleConfirmation.model_result : null;
  return <section aria-label="Последовательность этапов задачи" className="task-stage-graph">
    <h2>Последовательность этапов</h2>
    <details onToggle={event=>setShowPhases(event.currentTarget.open)}><summary>Посмотреть семь фаз</summary>
      {showPhases && <ShadowDagPhases key={runId} runId={runId}/>}
    </details>
    <ReviewCheckpointResume key={runId} runId={runId}/>
    <ReviewCheckpointResume key={runId+'-style'} runId={runId} stage={2}/>
    {graph && ['succeeded','paused_user','cancelled'].includes(graph.run_status) && <ReviewStageSelection key={runId+'-stages'} runId={runId}/>}
    {frozenPlan ? <p>Показан сохранённый маршрут задачи до итоговой проверки.</p>
      : <p>Для этого запуска доступен сохранённый порядок, не полный граф зависимостей.</p>}
    {q.isLoading && <p role="status">Загружаем этапы…</p>}
    {q.isFetching && !q.isLoading && graph && <p role="status">Обновляем последовательность; пока показаны последние полученные данные.</p>}
    {q.error ? <div role="alert"><p>Не удалось загрузить последовательность. Состояние этапов неизвестно.</p>
      <button type="button" className="button" onClick={() => void q.refetch()}>Повторить загрузку этапов</button></div>
      : !q.isLoading && !graph ? <p role="alert">Получены неполные или неподдерживаемые данные этапов.</p>
      : graph && <>
        {graph.sequence_source === 'current_code_default' ? <p>Показан предполагаемый порядок текущей версии сервиса; исторический порядок этого запуска не сохранён.</p>
          : graph.sequence_source === 'recorded' ? <p>Порядок взят из сохранённых данных запуска.</p>
          : <p>Происхождение порядка не распознано.</p>}
        {!!graph.unindexed_record_count && <p>Записей без позиции в последовательности: {graph.unindexed_record_count}. Их расположение неизвестно.</p>}
        {graph.limitations.length > 0 && <ul>{graph.limitations.map((item, index) => <li key={index}>{item}</li>)}</ul>}
        {editRoute && repeatRoute && <details>
          <summary>Маршрут при редактуре</summary>
          {editCycles.length > 0 && <ol aria-label="Редакторские циклы задачи">
            {editCycles.map(cycle => <li key={cycle.number}>
              Цикл {cycle.number}. {cycleStates.get(cycle.state)}.
              {cycle.editor_index !== null && graph.stages[cycle.editor_index]?.role === 'editor'
                && <> <a href={'#task-stage-' + cycle.editor_index}>К этапу редактуры</a></>}
              {cycle.decision_index !== null && graph.stages[cycle.decision_index]?.role === 'quality_verifier'
                && <> · <a href={'#task-stage-' + cycle.decision_index}>К независимой проверке перед правкой</a></>}
            </li>)}
          </ol>}
          <p>Первый цикл начинается после независимой проверки, если есть конкретные замечания и доступна попытка.</p>
          <p>{editRoute}</p>
          {editBranch?.optional === 'regression_original' && <p>Если предыдущая версия отличается от исходной, также проводится сравнение с исходной версией.</p>}
          <p>При отрицательном или неопределённом результате сравнения редактура останавливается.</p>
          <p>После успешного сравнения проверки выполняются для новой ревизии.</p>
          <p>{repeatRoute}</p>
          <p>Второй цикл требует новых обоснованных замечаний, доступной попытки и подтверждённых результатов первого цикла. Повторение прежнего замечания останавливает автоматическую правку.</p>
          <p>Когда независимая проверка завершена без препятствий, сервер проводит итоговую проверку.</p>
        </details>}
        {!graph.stages.length ? <p>Последовательность не сохранена или не распознана.</p> : <ol>
          {graph.stages.map(stage => <li key={stage.index} id={'task-stage-' + stage.index}
            aria-current={stage.index === graph.current_index ? 'step' : undefined}>
            <strong>{stage.role ? roles[stage.role] || 'Нераспознанный этап' : 'Нераспознанный этап'}</strong>
            {' · '}{states[stage.state] || 'Состояние неизвестно'}
            {stage.index === graph.current_index && currentRequirement && <p>{currentRequirement}</p>}
            {stage.index === graph.current_index && graph.run_status === 'paused_user' && continuationAnchor && <p>
              <a href={'#' + continuationAnchor}>Проверить возможность продолжения</a>
            </p>}
            {stage.record_count > 0 && <p>Сохранено записей: {stage.record_count}.</p>}
            {!!stage.checkpoint?.quote_rejections && <p>Отклонено попыток из-за цитаты: {stage.checkpoint.quote_rejections}.</p>}
            {stage.checkpoint?.regression_status && regressionStates.has(stage.checkpoint.regression_status)
              && <p>{regressionStates.get(stage.checkpoint.regression_status)}</p>}
            {stage.result && <>
              <p>{stage.result.source === 'reused' ? 'Использован прежний ответ; это не новый вызов.'
                : stage.result.source === 'recorded' ? 'Сведения взяты из записи этапа.' : 'Происхождение ответа неизвестно.'}</p>
              {stage.result.source === 'reused' && stage.result.origin_run_id &&
                <Link to={'/runs?run=' + encodeURIComponent(stage.result.origin_run_id) + '#task-details'}>Открыть исходную задачу</Link>}
              <p>{stage.result.transport === 'provider' ? 'В записи указан ответ провайдера.'
                : stage.result.transport === 'test' ? 'В записи указан тестовый транспорт.'
                : stage.result.transport === 'local' ? 'Проверка выполнена локально без вызова модели.' : 'Транспорт неизвестен.'}
                {stage.result.transport !== 'local' && ` Модель в записи: ${stage.result.actual_model || 'неизвестна'}${stage.result.provider ? ` · ${stage.result.provider}` : ''}.`}</p>
            </>}
            {stage.checkpoint && <details className="stage-checkpoint">
              <summary>Контрольная точка этапа {stage.index + 1}</summary>
              <p>{attemptStates.get(stage.checkpoint.last_status) || states.unknown}.</p>
              {stage.checkpoint.revision_id && <p>Исходная ревизия <code>{stage.checkpoint.revision_id}</code></p>}
              {stage.checkpoint.result_revision_id && <p>Новая ревизия <code>{stage.checkpoint.result_revision_id}</code></p>}
              {!stage.result && stage.checkpoint.actual_model && <p>Модель последней попытки <code>{stage.checkpoint.actual_model}</code>
                {stage.checkpoint.provider && ` · ${stage.checkpoint.provider}`}
                {stage.checkpoint.transport === 'test' && ' · тестовый транспорт'}
              </p>}
            </details>}
            {styleConfirmation?.index === stage.index && <p>
              <strong>Независимое подтверждение стиля</strong>
              {' · '}{states[String(styleConfirmation.state)] || states.unknown}.
              {typeof styleModel?.assessment === 'string' && ` ${styleAssessments[styleModel.assessment] || ''}`}
              {typeof styleModel?.actual_model === 'string' && ` Модель в записи: ${styleModel.actual_model}.`}
              {styleModel?.transport === 'provider' && ' В записи указан ответ провайдера.'}
              {styleModel?.transport === 'test' && ' В записи указан тестовый транспорт.'}
            </p>}
          </li>)}
        </ol>}
        {finalChecks.length > 0 && <div><h3>Итоговая проверка сервера</h3>
          {finalChecks.map((check, index) => <p key={index}>
            {check.from_previous_cycle === true && 'Прошлый цикл. '}
            {check.id === 'final:pending' ? states[String(check.state)] || states.unknown
              : check.result_recorded !== true ? 'Запись проверки неполная.'
              : check.recorded_status === 'PASS' ? 'В истории записано: пройдена.'
              : check.recorded_status === 'FAIL' ? 'В истории записано: не пройдена.'
              : check.recorded_status === 'INCONCLUSIVE' ? 'В истории записано: недостаточно данных.'
              : 'Результат в истории не распознан.'}
            {check.result_recorded === true && ' Актуальность результата нужно проверять отдельно.'}
            {check.id === 'final:pending' && typeof execution?.terminal_transition === 'string'
              && ` ${requirements.get(execution.terminal_transition) ?? ''}`}
            {check.id === 'final:pending' && graph.run_status === 'paused_user' && continuationAnchor &&
              <> <a href={'#' + continuationAnchor}>Проверить возможность продолжения</a></>}
          </p>)}
        </div>}
        <p>Идентификаторы моделей и транспорт показаны по сохранённым метаданным и не являются независимым подтверждением вызова.</p>
      </>}
  </section>;
}
