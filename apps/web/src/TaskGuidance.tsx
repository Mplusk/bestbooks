import { Link } from 'react-router-dom';
import type { Job } from './api';
import { invalidModelIdentity } from './providerOptions';
import { extractionHasStoryEvents, hasUnknownExtractionRunOutcome } from './RecheckExtraction';
import { availableJobActions } from './jobStatus';

type Issue = { severity?: string; category?: string; description?: string; message?: string; quote?: string; suggestion?: string; fact_id?: string; source_ids?: string[] };
type BlockedFact = { fact_id?: string; subject?: string; predicate?: string; quote?: string; reason?: string };
type WorldState = { id?: string; entity?: string; predicate?: string; value?: string };
type TriageItem = Issue & { source?: string };
type Report = { status?: string; revision_id?: string; issues?: Issue[]; coverage?: {
  not_run?: string[]; blocked_facts?: BlockedFact[];
  revision_id?: string;
  independent_review?: string;
  decision_reviews?: Record<string, unknown>;
  triage?: { version?: string; hard_blockers?: TriageItem[]; soft_warnings?: TriageItem[] };
  source_manifest?: { world?: { states?: WorldState[] } };
} };

const missing: Record<string, string> = {
  approved_plan_and_style: 'Нужны утверждённые план и стиль сцены.',
  independent_extraction_coverage: 'Проверяющий не подтвердил полноту извлечения фактов.',
  continuity_reviewer_extraction_span_coverage: 'Проверяющий канон не подтвердил полноту каждого фрагмента подходящими фактами и цитатами.',
  style_reviewer_extraction_span_coverage: 'Проверяющий стиль не подтвердил полноту каждого фрагмента подходящими фактами и цитатами.',
  extraction_span_manifest_invalid: 'Не удалось подтвердить, что проверена текущая версия текста.',
  independent_review: 'Не подтверждено, что две разные модели независимо проверили сцену и отличаются от автора.',
  decision_reviewers_not_independent: 'Не подтверждено, что авторское решение проверили две разные модели.',
  extraction_evidence: 'Нужно проверить цитаты и происхождение извлечённых фактов.',
  ambiguous_or_unknown_entity: 'Нужно уточнить, к каким карточкам мира относятся упоминания.',
  new_fact_requires_review: 'Новые факты требуют авторского рассмотрения.',
  fact_time_anchor_missing: 'Для событий нужно уточнить время по цитатам.',
  anchor_review_independence: 'Не подтверждена независимость моделей, проверявших временные привязки.',
  anchor_review_evidence: 'Не подтверждены исходные данные временных привязок.',
  continuity_reviewer_anchor_coverage: 'Проверяющий канон не оценил каждую принятую временную привязку.',
  style_reviewer_anchor_coverage: 'Проверяющий стиль не оценил каждую принятую временную привязку.',
  continuity_reviewer_anchor_evidence: 'Недостаточно данных для сверки временной привязки проверяющим канон.',
  style_reviewer_anchor_evidence: 'Недостаточно данных для сверки временной привязки проверяющим стиль.',
  continuity_reviewer_anchor_review: 'Проверяющий канон не завершил сверку временной привязки.',
  style_reviewer_anchor_review: 'Проверяющий стиль не завершил сверку временной привязки.',
  unsupported_formal_predicate: 'Некоторые утверждения нужно уточнить или разобрать отдельно.',
  unresolved_value_difference: 'Остались расхождения со сведениями мира.',
  conflicting_recorded_values: 'Есть противоречивые сведения о мире.',
  world_state_conflicts_or_unknown_time: 'Состояние мира или время события неоднозначны.',
  knowledge_source_missing: 'Не указан источник знания персонажа.',
  knowledge_holder_ambiguous_or_missing: 'Нужно уточнить, кто владеет знанием.',
  knowledge_holder_or_reader_scope: 'Нужно уточнить, кому и когда известно это сведение.',
  knowledge_time_or_state_uncertain: 'Время или состояние знания не подтверждено.',
  knowledge_inference_basis_missing: 'Не указано основание вывода персонажа.',
  unexpected_knowledge_basis: 'Нужно проверить основание знания.',
  author_decision_on_new_detail: 'Новая деталь требует решения автора.',
  creative_detail_review: 'Нужно подтвердить роль художественной детали.',
  scene_contract: 'Не завершена проверка действий сцены.',
  occurrence_review_failed: 'Проверяющий не согласился с классификацией действия; изучите его замечание.',
  occurrence_scope: 'Нужно уточнить участника и границы действия в сцене.',
  occurrence_rule_scope: 'Не удалось проверить действие относительно правил мира.',
  occurrence_actor_status: 'Не удалось проверить состояние участника в момент действия.',
  story_event_scope: 'Не удалось подтвердить участников или границы сюжетного события.',
  story_event_world_snapshot: 'Не удалось подтвердить снимок мира для сюжетного события.',
  story_event_actor_status: 'Не удалось подтвердить состояние участника события.',
  unsupported_triage_method: 'Версия правил разбора не поддерживается. Нужна новая проверка.',
  continuity_reviewer_occurrence_evidence: 'Проверяющий канон не подтвердил действие по этой цитате.',
  style_reviewer_occurrence_evidence: 'Проверяющий стиль не подтвердил действие по этой цитате.',
  continuity_reviewer_occurrence_scope: 'Проверяющий канон не подтвердил границы и последствия действия.',
  style_reviewer_occurrence_scope: 'Проверяющий стиль не подтвердил границы и последствия действия.',
  scene_time_scope: 'Нужно уточнить время действия сцены.',
  decision_scope_unresolved: 'Нужно уточнить область действия авторского решения.',
  decision_canon_not_supported: 'Авторское решение ещё не подтверждено проверкой канона.',
  identity_resolution_unverified: 'Не подтверждены связи упоминаний с карточками мира.',
  future_impact_change_request: 'Возможное изменение последующих событий требует отдельного разбора.',
};

const providerProblems: Record<string, string> = {
  checkpoint_protocol_conflict: 'Этап остановился до отправки модели из-за конфликта журналов проверки. Завершённые этапы сохранены.',
  quota_exhausted: 'Провайдер сообщил, что квота исчерпана. После восстановления квоты можно продолжить задачу; для другого подключения потребуется новый запуск, поскольку этот запомнил прежнюю модель.',
  context_overflow_required: 'Для выбранной модели полный контекст слишком велик или его размер нельзя подтвердить. На этом этапе запрос на генерацию не отправлен; предыдущие этапы могли выполняться и тарифицироваться. Выберите модель с подтверждённым большим контекстом или разделите задачу.',
  invalid_model_identity: invalidModelIdentity,
  incomplete: 'Провайдер вернул незавершённый ответ. Он не использован как результат этапа. Причина и расход показаны в данных этапа, если провайдер их сообщил.',
};

const issueTitles: Record<string, string> = {
  FORMAL_CANON: 'Возможное противоречие канону',
  EXTRACTION_OMISSION: 'Возможный пропуск факта',
  extraction_completeness: 'Неполное извлечение',
  FORMAL_RULE: 'Правило мира',
};

const reviewStatus: Record<string, string> = {
  PASS: 'подтверждает', FAIL: 'возражает', INCONCLUSIVE: 'не хватает данных',
};

function DecisionReviews({ reviews }: { reviews: Record<string, unknown> }) {
  const roles = [
    { key: 'continuity_reviewer', title: 'Проверяющий канон' },
    { key: 'style_reviewer', title: 'Проверяющий стиль' },
  ];
  return <details><summary>Как проверены авторские решения</summary>
    <p>Показаны сохранённые оценки ролей для авторских решений об извлечении. Сами оценки не вносят факты в канон и не подтверждают допуск.</p>
    {roles.map(({ key, title }) => {
      const entries = Array.isArray(reviews[key]) ? reviews[key].filter((row: unknown): row is Record<string, unknown> => !!row && typeof row === 'object' && !Array.isArray(row)) : [];
      return <section key={key} aria-label={title}><h5>{title}</h5>
        {entries.length ? <ul>{entries.map((row: Record<string, unknown>, index: number) => <li key={index}>
          <p>Оценка роли: {typeof row.status === 'string' && Object.hasOwn(reviewStatus, row.status) ? reviewStatus[row.status] : 'нет распознанного результата'}.</p>
          {typeof row.decision_id === 'string' && row.decision_id && <p>Идентификатор решения: {row.decision_id}</p>}
          {typeof row.quote === 'string' && row.quote ? <blockquote>{row.quote}</blockquote> : <p>Цитата не сохранена.</p>}
          <p>Основание: {typeof row.reason === 'string' && row.reason ? row.reason : 'не сохранено'}.</p>
        </li>)}</ul> : <p>Оценки этой роли в отчёте отсутствуют.</p>}
      </section>;
    })}
  </details>;
}

function finalReport(job: Job): Report | null {
  const step = job.steps?.slice().reverse().find((s) => s.role === 'final_validate');
  if (!step?.output) return null;
  try {
    const data: unknown = typeof step.output === 'string' ? JSON.parse(step.output) : step.output;
    return data && typeof data === 'object' && !Array.isArray(data) ? data as Report : null;
  } catch { return null; }
}

export function TaskGuidance({ job, bookId, currentRevisionId, onDecision, campaignManaged = false }: { job: Job; bookId?: string; currentRevisionId?: string; campaignManaged?: boolean; onDecision?: (factId: string, mode: 'correct_assertion' | 'reject_inaccurate') => void }) {
  const report = finalReport(job);
  const issues = Array.isArray(report?.issues) ? report.issues : [];
  const notRun = Array.isArray(report?.coverage?.not_run) ? report.coverage.not_run : [];
  const blockedFacts = Array.isArray(report?.coverage?.blocked_facts) ? report.coverage.blocked_facts : [];
  const triage = report?.coverage?.triage;
  const hasTriage = triage?.version === 'triage-v1' && Array.isArray(triage.hard_blockers) && Array.isArray(triage.soft_warnings);
  const important = hasTriage
    ? triage.hard_blockers!.filter((item) => item?.source === 'issue')
    : issues.filter((i) => i && (i.severity === 'major' || i.severity === 'blocker'));
  const warnings = hasTriage
    ? triage.soft_warnings!.filter((item) => item?.source === 'issue')
    : issues.filter((i) => i && (i.severity === 'minor' || i.severity === 'info'));
  const states = Array.isArray(report?.coverage?.source_manifest?.world?.states)
    ? report.coverage.source_manifest.world.states : [];
  const sceneLink = job.project_id && job.scene_id
    ? `/projects/${encodeURIComponent(job.project_id)}/scenes/${encodeURIComponent(job.scene_id)}` : null;
  const extraction = job.steps?.filter((s) => s.role === 'extractor' && ['succeeded', 'reused'].includes(s.status)) ?? [];
  const canRecheck = job.kind === 'review' && !job.branch_id && sceneLink && ['paused_review', 'succeeded'].includes(job.status)
    && extraction.length === 1 && !!extraction[0].target_revision_id && !!extraction[0].extraction?.ids?.length
    && !extraction[0].extraction?.rejected?.length && !extractionHasStoryEvents(extraction[0]) && !hasUnknownExtractionRunOutcome(job)
    && (extraction[0].status !== 'reused' || !!extraction[0].origin_run_id);
  const titles: Record<string, string> = {
    PASS: 'Итоговая проверка пройдена', FAIL: 'Есть существенные замечания',
    INCONCLUSIVE: 'Проверка не завершена', STALE: 'Результат устарел',
  };
  const state = report?.status ? titles[report.status] : null;
  const revision = report?.revision_id || report?.coverage?.revision_id;
  const source = !!revision && !!currentRevisionId && revision === currentRevisionId && extraction.length === 1 && extraction[0].status === 'succeeded' && !extraction[0].extraction?.rejected?.length
    && extraction[0].target_revision_id === revision ? extraction[0] : null;
  const compareParams = new URLSearchParams({ project: job.project_id || '', book: bookId || '', scene: job.scene_id || '', kind: 'compare' });
  function actions(quote?: string, factId?: string, comment?: string) {
    const decisionAvailable = !!(onDecision && factId && source?.extraction?.ids?.includes(factId));
    return <div className="finding-actions">
      <p><strong>Принятие в канон.</strong> Отдельное принятие этого замечания недоступно. Условия принятия сцены проверяются в её отчёте.</p>
      {sceneLink && !job.branch_id && <Link to={sceneLink}>Проверить условия принятия сцены</Link>}
      <p><strong>Художественный приём.</strong> Отдельного действия «игнорировать как художественный приём» пока нет; замечание остаётся в отчёте.</p>
      {decisionAvailable && <>
        <p>Если утверждение извлечено неточно, можно открыть авторский разбор. Это не меняет канон и потребует отдельного подтверждения.</p>
        <button type="button" onClick={() => onDecision!(factId!, 'correct_assertion')}>Разобрать исправление утверждения</button>{' '}
        <button type="button" onClick={() => onDecision!(factId!, 'reject_inaccurate')}>Разобрать неточное извлечение</button>
      </>}
      {quote && revision && currentRevisionId === revision && bookId && sceneLink && !job.branch_id ? <>
        <p>Для точечной правки сначала предложите замену и сравните варианты; текст не изменится автоматически.</p>
        <Link to={'/runs?' + compareParams.toString() + '#task-start'} state={{ comparisonDraft: {
          project: job.project_id, book: bookId, scene: job.scene_id, revision, quote, comment: comment || '',
        } }}>Подготовить точечную правку</Link>
      </> : <p>Точечная правка недоступна: нет цитаты, актуальная версия не подтверждена или не найдена книга. Откройте сцену для сверки.</p>}
    </div>;
  }
  return (
    <section className="quality-report" aria-label="Что делать с задачей">
      <h4>Что делать дальше</h4>
      {['queued', 'running', 'waiting_retry', 'pause_requested', 'cancel_requested'].includes(job.status) &&
        <p>Задача ещё выполняется или ожидает своей очереди. Дождитесь результата.</p>}
      {job.status === 'waiting_disclosure' && <p>Проверяется возможность передачи контекста предыдущей сцены.</p>}
      {job.status === 'unknown_remote_outcome' && <p>Ответ от провайдера не получен. Неизвестно, завершился ли запрос и был ли он тарифицирован. Проверьте состояние у провайдера перед повторной отправкой.</p>}
      {job.status === 'paused_stale' && <p>После запуска изменились исходные данные. Откройте актуальную сцену и при необходимости запустите новую проверку.</p>}
      {job.status === 'paused_provider' && <p>{providerProblems[job.error || ''] || 'Проверка остановилась из-за проблемы с моделью или подключением. Изучите причину ниже и проверьте настройки ИИ. После устранения причины выберите доступное действие задачи.'}</p>}
      {job.status === 'paused_user' && <p>{campaignManaged ? 'Задача приостановлена вместе с кампанией.' : 'Задача приостановлена. Её можно продолжить или отменить кнопками ниже.'}</p>}
      {!campaignManaged && ['paused_user', 'paused_provider'].includes(job.status) && availableJobActions(job.status, job.error, job.kind).includes('resume') &&
        <p>«Продолжить» повторно запускает остановленный этап, сохраняя завершённые этапы. Сервер проверит исходный снимок; при изменении текста или контекста задача остановится.</p>}
      {job.status === 'failed' && <p>Задача завершилась с ошибкой. Изучите причину ниже перед повторной попыткой.</p>}
      {job.status === 'cancelled' && <p>Задача отменена. Для новой проверки потребуется отдельный запуск.</p>}
      {job.kind === 'review' && ['paused_review', 'succeeded'].includes(job.status) && <>
        <p><strong>{state || 'Итоговый отчёт не подтверждён'}</strong></p>
        {report && <p>Результат относится к версии текста и контексту на момент проверки. Откройте сцену, чтобы сверить актуальную версию.</p>}
        {revision && currentRevisionId && revision !== currentRevisionId && <p role="alert">Текст сцены изменился после проверки. Этот отчёт относится к прежней версии; откройте текущую сцену и проверьте её заново.</p>}
        {!report && <p>Итоговый этап отсутствует. Изучите этапы ниже и запустите новую проверку после устранения причины остановки.</p>}
        {report?.coverage?.independent_review === 'PASS' && <p>Сервер подтвердил разные фактические модели проверяющих и условия проверки. Независимость выводов и правильность замечаний не гарантированы; сцена отдельно не принята.</p>}
        {report?.coverage?.independent_review === 'INCONCLUSIVE' && <p>Разные фактические модели проверяющих или другие условия проверки не подтверждены. Сведения о моделях доступны в разделе «Модели в задаче».</p>}
        {report?.coverage?.decision_reviews && typeof report.coverage.decision_reviews === 'object' && !Array.isArray(report.coverage.decision_reviews) && <DecisionReviews reviews={report.coverage.decision_reviews} />}
        {!!notRun.length && <><p>Осталось проверить</p><ul>{[...new Set(notRun.map((code) => missing[code] || 'Нужна дополнительная проверка в отчёте.'))].map((s) => <li key={s}>{s}</li>)}</ul></>}
        {!!blockedFacts.length && <details><summary>Утверждения, которым нужен разбор ({blockedFacts.length})</summary>
          <p>Показаны цитаты, для которых проверка выявила перечисленные ниже причины. Другие причины могут быть указаны в отчёте.</p>
          <ul>{blockedFacts.map((fact, i) => <li key={(fact.fact_id || 'fact') + ':' + fact.reason + ':' + i}>
            <strong>{fact.subject || 'Утверждение'}{fact.predicate ? ' · ' + fact.predicate : ''}</strong>
            <p>{missing[fact.reason || ''] || 'Нужна дополнительная проверка в отчёте.'}</p>
            {fact.quote && <blockquote>{fact.quote}</blockquote>}
            {actions(fact.quote, fact.fact_id, missing[fact.reason || ''])}
          </li>)}</ul>
          <p>Подробнее изучите утверждения в разделе «Авторский разбор извлечения» и причины в отчёте. Для некоторых причин может потребоваться дополнительная проверка.</p>
        </details>}
        {!!important.length && <><p>Существенные замечания: {important.length}</p><ul>{important.map((issue, i) => <li key={i}>
          <details open={i === 0}>
          <summary>{issueTitles[issue.category || ''] || 'Замечание'} · {i + 1}</summary>
          {issue.category === 'FORMAL_CANON' && <p><strong>Возможное противоречие канону</strong></p>}
          <p><strong>Что не так: </strong><span>{issue.description || issue.message || 'Проверяющий не объяснил проблему. Изучите полный отчёт.'}</span></p>
          {issue.quote && <><p>Фрагмент текста:</p><blockquote>{issue.quote}</blockquote></>}
          {issue.category === 'FORMAL_CANON' && (() => {
            const related = states.filter((state) => typeof state.id === 'string' && issue.source_ids?.includes(state.id));
            return related.length ? <div><p>Зарегистрированное состояние из снимка проверки:</p><ul>{related.map((state, index) =>
              <li key={state.id || index}>{[state.entity, state.predicate, state.value].filter(Boolean).join(' · ')}</li>)}</ul></div>
              : <p>Само состояние канона в этом отчёте не приведено. Откройте мир и хронологию для сверки.</p>;
          })()}
          {issue.suggestion ? <p><strong>Предложение проверяющего: </strong><span>{issue.suggestion}</span></p> : <p>Проверяющий не указал безопасный способ исправления. Уточните причину перед правкой.</p>}
          {actions(issue.quote, issue.fact_id, issue.description || issue.message)}
          </details>
        </li>)}</ul></>}
        {!!warnings.length && <details><summary>Предупреждения, не помеченные как существенные ({warnings.length})</summary>
          <p>Модель могла ошибиться. Эти замечания не подтверждают готовность сцены.</p>
          <ul>{warnings.map((issue, i) => <li key={i}>
            <p>{issue.description || issue.message || 'Изучите полный отчёт.'}</p>
            {issue.quote && <blockquote>{issue.quote}</blockquote>}
          </li>)}</ul>
        </details>}
        {report?.status === 'PASS'
          ? job.branch_id
            ? <p>Проверка относится к варианту в отдельной ветке. Откройте ветку, чтобы проверить дальнейшие действия.</p>
            : <p>Откройте сцену, найдите этот отчёт в разделе «Отчёты и замечания» и проверьте условия принятия. Сервер повторно сверит текущую версию и канон.</p>
          : <p>Изучите замечания и цитаты ниже. После исправления или разбора фактов запустите проверку заново. Сцена не принимается автоматически.</p>}
        {canRecheck && <p>Если текст и настройки извлечения не изменились, доступна кнопка «Проверить заново с этим извлечением» ниже.</p>}
      </>}
      {job.kind !== 'review' && job.status === 'paused_review' && <p>Откройте результаты этапов ниже и разберите замечания. Предложенные изменения требуют отдельного решения автора.</p>}
      {job.kind !== 'review' && job.status === 'succeeded' && <p>Задача завершилась. Ознакомьтесь с отчётом и предложениями ниже. Готовность книги проверяется отдельно.</p>}
      {sceneLink && !job.branch_id && <Link className="button" to={sceneLink}>Открыть сцену и её отчёты</Link>}
    </section>
  );
}
