import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { api, json } from './api';
import { OmissionProposals } from './OmissionProposals';

type Item = { status?: string; quote?: string; reason?: string; description?: string; suggestion?: string };
type Step = { role?: string; output?: { reason?: string; actor_coreference?: string; object_identity?: string; recipient_identity?: string; narrated_intention?: string; actor_only_visibility?: string; action_not_shown_completed?: string; items?: Item[]; effective_fact_assessments?: Item[]; extraction_span_assessments?: { status?: string; reason?: string; omissions?: Item[] }[] }; actual_model?: string; provider?: string };
type Job = { id: string; kind: string; scene_id?: string; status: string; error?: string | null;
  source_manifest?: { correction_snapshot?: { snapshot_hash?: string; parent_snapshot_hash?: string }; intention_review_context?: { validation_id?: string; proposal_id?: string; derivative_run_id?: string }; omission_proposal_versions?: { version: number }[] }; steps?: Step[] };
const labels: Record<string, string> = {
  queued: 'Ожидает запуска', running: 'Проверяется', waiting_retry: 'Ожидает повтора',
  succeeded: 'Две проверки завершены', paused_review: 'Нужен разбор замечаний',
  paused_stale: 'Исходные данные изменились', paused_provider: 'Проблема модели или подключения',
  unknown_remote_outcome: 'Результат обращения к модели неизвестен', failed: 'Ошибка',
  cancelled: 'Отменено', paused_user: 'Приостановлено',
};

export function SnapshotReview({ projectId, sceneId, validationId, revisionId, snapshotHash, canonHeadId = null, omissions, current, disabled }: {
  projectId: string; sceneId: string; validationId: string; revisionId: string; snapshotHash: string; canonHeadId?: string | null; omissions: Record<string, unknown>[]; current: boolean; disabled: boolean;
}) {
  const client = useQueryClient();
  const [ready, setReady] = useState(false);
  const [intentions, setIntentions] = useState<{id: string; value: string}[]>([]);
  const key = ['snapshot-reviews', projectId, sceneId, snapshotHash];
  const history = useQuery({ queryKey: key, refetchInterval: 10000, queryFn: async () => {
    const list = await api<{ items: Job[] }>(`/jobs?project_id=${encodeURIComponent(projectId)}`);
    const candidates = list.items.filter(j => ['correction_review', 'intention_review'].includes(j.kind) && j.scene_id === sceneId);
    const details = await Promise.all(candidates.map(j => api<Job>(`/jobs/${encodeURIComponent(j.id)}`)));
    return details.filter(j => j.source_manifest?.correction_snapshot?.snapshot_hash === snapshotHash || j.source_manifest?.correction_snapshot?.parent_snapshot_hash === snapshotHash || j.source_manifest?.intention_review_context?.validation_id === validationId);
  }});
  const start = useMutation({ mutationFn: () => api<Job>(
    `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/correction-snapshot-reviews`,
    json({ validation_id: validationId, expected_snapshot_hash: snapshotHash }),
  ), onSuccess: () => { void client.invalidateQueries({ queryKey: key }); } });
  const all = history.data ?? [];
  const existing = all.filter(j => j.source_manifest?.correction_snapshot?.snapshot_hash === snapshotHash);
  const derived = all.filter(j => j.source_manifest?.correction_snapshot?.parent_snapshot_hash === snapshotHash);
  const approved = existing.find(j => j.status === 'succeeded');
  const reviewedDerivative = derived.find(j => j.status === 'succeeded');
  const next = useMutation({ mutationFn: (parent: string) => api<Job>(
    `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/correction-snapshot-reviews`,
    json({ validation_id: validationId, expected_snapshot_hash: snapshotHash, parent_review_run_id: parent }),
  ), onSuccess: () => { void client.invalidateQueries({ queryKey: key }); } });
  const checkIntention = useMutation({ mutationFn: ({ parent, derivative, proposal }: {parent: string; derivative: string; proposal: string}) => api<Job>(
    `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/intention-reviews`,
    json({ validation_id: validationId, parent_review_run_id: parent, derivative_run_id: derivative, proposal_id: proposal }),
  ), onSuccess: () => { void client.invalidateQueries({ queryKey: key }); } });
  const completedIntentions = intentions.map(item => all.find(job => job.kind === 'intention_review' && job.status === 'succeeded'
    && job.source_manifest?.intention_review_context?.proposal_id === item.id
    && job.source_manifest?.intention_review_context?.derivative_run_id === reviewedDerivative?.id));
  const saveReport = useMutation({ mutationFn: ({parent, derivative, reviewIds}: {parent: string; derivative: string; reviewIds: string[]}) => api<{status: string}>(
    `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(sceneId)}/correction-validation-reports`,
    json({expected_revision_id: revisionId, expected_canon_head_id: canonHeadId, original_validation_id: validationId,
      snapshot_review_run_id: parent, derivative_review_run_id: derivative, intention_review_run_ids: reviewIds}),
  ), onSuccess: () => { void client.invalidateQueries({ queryKey: ['reports', projectId, sceneId] }); } });
  const blocked = existing.some(j => ['queued', 'running', 'waiting_retry', 'paused_user', 'paused_provider', 'succeeded', 'unknown_remote_outcome'].includes(j.status));
  return <section aria-label="Проверка снимка исправлений" className="finding">
    <strong>Снимок исправлений и пропусков</strong>
    <p>Две разные модели проверят предложения и цитаты. Это подготовительная проверка: факты в канон не добавляются, готовность книги не подтверждается. Запуск вызывает модели и может расходовать средства; Google не используется.</p>
    {!current && <p>Снимок относится к другой версии сцены. Запустите новую проверку сцены.</p>}
    {history.isError && <p role="alert">Не удалось загрузить историю проверок снимка.</p>}
    <button className="button" disabled={disabled || !current || start.isPending || history.isLoading || history.isError || blocked || existing.length >= 3}
      onClick={() => start.mutate()}>{start.isPending ? 'Запускаем…' : 'Проверить снимок двумя моделями'}</button>
    {existing.length >= 3 && <p>Достигнут предел трёх проверок этого снимка.</p>}
    {start.error && <p role="alert">{start.error instanceof Error ? start.error.message : 'Не удалось запустить проверку.'}</p>}
    {approved && <>
      {omissions.length > 0 && <OmissionProposals projectId={projectId} sceneId={sceneId} validationId={validationId} revisionId={revisionId} snapshotHash={snapshotHash} omissions={omissions} disabled={disabled || !current} onReady={setReady} onIntentions={setIntentions} />}
      <button className="button" disabled={disabled || !current || next.isPending || (omissions.length > 0 && !ready) || derived.some(j => ['queued', 'running', 'waiting_retry', 'unknown_remote_outcome'].includes(j.status))}
        onClick={() => next.mutate(approved.id)}>Проверить исправленное извлечение</button>
      <p>Проверка использует текущие сохранённые версии предложений и повторно оценивает покрытие текста двумя моделями.</p>
      {next.error && <p role="alert">{next.error instanceof Error ? next.error.message : 'Не удалось запустить проверку.'}</p>}
      {intentions.map(item => <div key={item.id}><p>Намерение: {item.value}</p>
        <button className="button" disabled={disabled || !current || !reviewedDerivative || checkIntention.isPending || all.some(job => job.kind === 'intention_review' && job.source_manifest?.intention_review_context?.proposal_id === item.id && ['queued', 'running', 'waiting_retry', 'paused_user', 'paused_provider', 'succeeded', 'unknown_remote_outcome'].includes(job.status))}
          onClick={() => reviewedDerivative && checkIntention.mutate({parent: approved.id, derivative: reviewedDerivative.id, proposal: item.id})}>Проверить намерение двумя моделями</button>
      </div>)}
      {checkIntention.error && <p role="alert">{checkIntention.error instanceof Error ? checkIntention.error.message : 'Не удалось запустить проверку намерения.'}</p>}
      {reviewedDerivative && <><button className="button" disabled={disabled || !current || saveReport.isPending || (omissions.length > 0 && !ready) || completedIntentions.some(job => !job)}
        onClick={() => saveReport.mutate({parent: approved.id, derivative: reviewedDerivative.id, reviewIds: completedIntentions.map(job => job!.id)})}>Сохранить отчёт о проверке</button>
        <p>Отчёт отражает проверенные данные и оставшиеся ограничения; он не принимает факты в канон.</p></>}
      {saveReport.error && <p role="alert">{saveReport.error instanceof Error ? saveReport.error.message : 'Не удалось сохранить отчёт.'}</p>}
      {saveReport.data && <p role="status">{saveReport.data.status === 'INCONCLUSIVE' ? 'Проверка не завершена: откройте новый отчёт, чтобы увидеть оставшиеся ограничения.' : `Статус отчёта: ${saveReport.data.status}`}</p>}
    </>}
    {all.map(job => <div key={job.id}>
      <p>{job.kind === 'intention_review' ? 'Проверка намерения' : job.source_manifest?.correction_snapshot?.parent_snapshot_hash ? 'Проверка исправленного извлечения' : 'Проверка исходного снимка'}{job.source_manifest?.omission_proposal_versions?.length ? ` · версии предложений: ${job.source_manifest.omission_proposal_versions.map(v => v.version).join(', ')}` : ''}</p>
      <p><strong>{labels[job.status] || `Статус: ${job.status}`}</strong>{job.error ? ` · ${job.error}` : ''}</p>
      {(job.steps ?? []).filter(step => step.output).map((step, index) => <div key={index}>
        <p>Проверяющий {step.role?.endsWith('_a') ? '1' : '2'}{step.actual_model ? ` · ${step.provider || ''} ${step.actual_model}` : ''}</p>
        {job.kind === 'intention_review' && step.output?.reason && <p>{step.output.reason}</p>}
        {[...(step.output?.items ?? []), ...(step.output?.effective_fact_assessments ?? [])].filter(item => item.status !== 'PASS').map((item, i) => <p key={i}>{item.quote && <>«{item.quote}» — </>}{item.reason || 'Проверку не удалось завершить.'}</p>)}
        {(step.output?.extraction_span_assessments ?? []).filter(item => item.status === 'MISSING' || item.status === 'INCONCLUSIVE').map((item, i) => <p key={i}>{item.reason || 'Фрагмент требует проверки.'}{item.omissions?.map((omission, k) => <span key={k}> {omission.quote && `«${omission.quote}»`} {omission.description || omission.reason} {omission.suggestion}</span>)}</p>)}
      </div>)}
    </div>)}
  </section>;
}
