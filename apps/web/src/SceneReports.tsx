import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { api } from './api';
import { SnapshotReview } from './SnapshotReview';
const statuses: Record<string, string> = {
  PASS: 'Проверка пройдена', FAIL: 'Есть существенные замечания',
  INCONCLUSIVE: 'Проверка не завершена', STALE: 'Результат устарел',
};
const severities: Record<string, string> = { blocker: 'Блокирует принятие', major: 'Существенное замечание', minor: 'Небольшое замечание', info: 'Информация' };
const categories: Record<string, string> = {
  MISSING_COVERAGE: 'Неполная проверка', PROTECTED_SPAN: 'Защищённый фрагмент', FORMAL_RULE: 'Правило мира',
  EXTRACTION_OMISSION: 'Пропущенное событие',
  FORMAL_CANON: 'Канон', FUTURE_IMPACT: 'Влияние на последующие события',
  DECISION_ATOM_REVIEW: 'Проверка части решения', DECISION_REVIEW: 'Проверка решения автора',
};
const evidence: Record<string, string> = { verified_quote: 'Цитата подтверждена в тексте', INVALID_EVIDENCE: 'Цитата не подтверждена в тексте' };
const missing: Record<string, string> = {
  approved_plan_and_style: 'Нужны утверждённые план и стиль сцены.',
  independent_extraction_coverage: 'Проверяющий не подтвердил полноту извлечения фактов.',
  continuity_reviewer_extraction_span_coverage: 'Проверяющий канон не подтвердил полноту каждого фрагмента подходящими фактами и цитатами.',
  style_reviewer_extraction_span_coverage: 'Проверяющий стиль не подтвердил полноту каждого фрагмента подходящими фактами и цитатами.',
  extraction_span_manifest_invalid: 'Не удалось подтвердить, что проверена текущая версия текста.',
  independent_review: 'Нужна проверка результата другой фактической моделью; текущую модель или источник определить не удалось.',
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
  unsupported_formal_predicate: 'Некоторые утверждения нужно разобрать отдельно.',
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
  story_event_scope: 'Не удалось подтвердить участников или условия проверки сюжетного события.',
  story_event_actor_status: 'Не удалось подтвердить состояние участника в момент сюжетного события.',
  scene_time_scope: 'Нужно уточнить время действия сцены.',
  decision_scope_unresolved: 'Нужно уточнить область действия авторского решения.',
  decision_canon_not_supported: 'Авторское решение ещё не подтверждено проверкой канона.',
  identity_resolution_unverified: 'Не подтверждены связи упоминаний с карточками мира.',
  future_impact_change_request: 'Возможное изменение последующих событий требует отдельного разбора.',
  unsupported_triage_method: 'Версия правил разбора не поддерживается. Нужна новая проверка.',
};
type Issue = {
  category?: string;
  severity?: string;
  description?: string;
  message?: string;
  quote?: string;
  suggestion?: string;
  evidence_status?: string;
};
type Report = {
  id: string;
  revision_id: string;
  status: string;
  coverage: {
    reason?: string;
    completed?: string[];
    not_run?: string[];
    kind?: string;
    branch_id?: string | null;
    base_canon_head_id?: string | null;
    triage?: { version?: string; soft_warnings?: Issue[] };
    extraction_snapshot_v1?: { snapshot_hash?: string; status?: string; omissions?: Record<string, unknown>[] };
  };
  issues: Issue[];
  created_at: string;
};
export function SceneReports({
  projectId,
  sceneId,
  revisionId,
  onAccept,
  disabled,
}: {
  projectId: string;
  sceneId: string;
  revisionId: string;
  onAccept?: (report: Report, warningsAcknowledged?: boolean) => void;
  disabled: boolean;
}) {
  const [opened, setOpened] = useState<Set<string>>(() => new Set());
  const [reviewedWarnings, setReviewedWarnings] = useState<Set<string>>(() => new Set());
  const q = useQuery({
    queryKey: ['reports', projectId, sceneId],
    queryFn: () =>
      api<Report[]>(
        `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/checks`,
      ),
    refetchInterval: 10000,
  });
  return (
    <div className="reports">
      <h3>Отчёты и замечания</h3>
      {q.isLoading ? (
        <p>Загрузка…</p>
      ) : q.error ? (
        <p className="error">Не удалось загрузить отчёты.</p>
      ) : q.data?.length ? (
        q.data.map((r) => (
          <details key={r.id} onToggle={(event) => {
            const isOpen = event.currentTarget.open;
            setOpened(old => { const next = new Set(old); if (isOpen) next.add(r.id); else next.delete(r.id); return next; });
          }}>
            <summary>
              {r.coverage?.kind === 'omission_acceptance_v1' ? 'Проверены отдельные намерения' : statuses[r.status] || `Результат: ${r.status}`} · {r.revision_id === revisionId ? 'Текущая версия' : 'Другая версия'} ·{' '}
              {new Date(r.created_at).toLocaleString('ru-RU')}
            </summary>
            {r.coverage?.reason && <p>{r.coverage.reason}</p>}
            {r.coverage?.kind === 'omission_acceptance_v1' && <p>Проверены только перечисленные намерения. Этот отчёт не подтверждает готовность сцены или книги и не изменяет канон.</p>}
            {opened.has(r.id) && r.coverage?.extraction_snapshot_v1?.status === 'pending_review' && r.coverage.extraction_snapshot_v1.snapshot_hash &&
              <SnapshotReview projectId={projectId} sceneId={sceneId} validationId={r.id}
                revisionId={r.revision_id} omissions={r.coverage.extraction_snapshot_v1.omissions ?? []}
                snapshotHash={r.coverage.extraction_snapshot_v1.snapshot_hash} canonHeadId={r.coverage.base_canon_head_id ?? null} current={r.revision_id === revisionId} disabled={disabled} />}
            {Boolean(r.coverage?.not_run?.length) && <>
              <p>Осталось проверить:</p>
              <ul>{(r.coverage?.not_run ?? []).map((code, i) => <li key={i}>{missing[code] || `Требуется дополнительная проверка: ${code}`}</li>)}</ul>
              <details><summary>Коды невыполненных проверок</summary><p>{r.coverage.not_run?.join(', ')}</p></details>
            </>}
            {r.issues?.length ? (
              r.issues.map((f, i) => (
                <div className="finding" key={i}>
                  <strong>
                    {severities[f.severity || ''] || f.severity || 'Замечание'}{f.category ? ` · ${categories[f.category] || f.category}` : ''}
                  </strong>
                  <p>{f.description || f.message}</p>
                  {f.quote && <blockquote>«{f.quote}»</blockquote>}
                  {f.evidence_status && <p>Проверка цитаты: {evidence[f.evidence_status] || f.evidence_status}</p>}
                  {f.suggestion && <p>Предложение: {f.suggestion}</p>}
                </div>
              ))
            ) : (
              <p>Замечаний в этом отчёте нет. Это не означает, что выполнены все проверки.</p>
            )}
            {r.revision_id !== revisionId ? (
              <p>Этот отчёт относится к другой версии текста. Запустите проверку текущей версии.</p>
            ) : r.status !== 'PASS' || !!r.coverage?.not_run?.length ? (
              <p>Изучите замечания и невыполненные проверки. После изменений или разбора фактов запустите проверку заново.</p>
            ) : null}
            {onAccept &&
              r.revision_id === revisionId &&
              r.status === 'PASS' &&
              r.coverage?.kind === 'final_validation' &&
              !r.coverage.branch_id &&
              !r.coverage.not_run?.length && (
                <>
                  <p>Перед принятием сервер сверит версию, канон и контекст проверки.</p>
                  {!!r.coverage.triage?.soft_warnings?.length && <label>
                    <input type="checkbox" checked={reviewedWarnings.has(r.id)} onChange={event => {
                      const checked = event.currentTarget.checked;
                      setReviewedWarnings(old => { const next = new Set(old); if (checked) next.add(r.id); else next.delete(r.id); return next; });
                    }} /> Я рассмотрел предупреждения этого отчёта ({r.coverage.triage.soft_warnings.length})
                  </label>}
                  <button className="button" disabled={disabled || (!!r.coverage.triage?.soft_warnings?.length && !reviewedWarnings.has(r.id))} onClick={() => onAccept(r, reviewedWarnings.has(r.id))}>
                    Принять сцену по этому отчёту
                  </button>
                </>
              )}
          </details>
        ))
      ) : (
        <p>Пока нет отчётов.</p>
      )}
    </div>
  );
}
