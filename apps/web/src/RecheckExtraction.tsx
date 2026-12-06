import { useRef, useState } from 'react';
import { api, json, type Job } from './api';

export function extractionHasStoryEvents(step: NonNullable<Job['steps']>[number]): boolean {
  try {
    const data: unknown = typeof step.output === 'string' ? JSON.parse(step.output) : step.output;
    if (!data || typeof data !== 'object' || !('facts' in data) || !Array.isArray(data.facts)) return false;
    return data.facts.some((fact: unknown) => !!fact && typeof fact === 'object' && 'predicate' in fact
      && typeof fact.predicate === 'string' && fact.predicate.trim().toLowerCase() === 'story_event');
  } catch { return false; }
}

export function hasUnknownExtractionRunOutcome(job: Job): boolean {
  return !!job.steps?.some(step => step.status === 'unknown_remote_outcome' || step.error === 'unknown_remote_outcome');
}

export function RecheckExtraction({ job, onQueued }: { job: Job; onQueued: (id: string) => void }) {
  const key = useRef<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const steps =
    job.steps?.filter((s) => s.role === 'extractor' && ['succeeded', 'reused'].includes(s.status)) ?? [];
  const step = steps[0];
  if (
    job.kind !== 'review' ||
    job.branch_id ||
    !job.scene_id ||
    !job.project_id ||
    !['paused_review', 'succeeded'].includes(job.status) ||
    steps.length !== 1 ||
    !step.target_revision_id ||
    !Array.isArray(step.extraction?.ids) ||
    step.extraction.rejected?.length
  )
    return null;
  const origin = step.status === 'reused' ? step.origin_run_id : job.id;
  if (!origin) return null;
  if (hasUnknownExtractionRunOutcome(job)) return <section className="quality-report">
    <h4>Повторная проверка канона и стиля</h4>
    <p>Результат предыдущего обращения неизвестен. Исходное извлечение нельзя безопасно использовать повторно; сначала проверьте состояние у провайдера.</p>
  </section>;
  if (extractionHasStoryEvents(step)) return <section className="quality-report">
    <h4>Повторная проверка канона и стиля</h4>
    <p>Это извлечение содержит сюжетные события. Их доказательства пока нельзя безопасно перенести в повторную проверку; потребуется новая проверка сцены с новым извлечением.</p>
  </section>;
  return (
    <section className="quality-report">
      <h4>Повторная проверка канона и стиля</h4>
      {step.status === 'reused' && (
        <button type="button" disabled={busy} onClick={() => onQueued(origin)}>
          Открыть исходное извлечение и решения
        </button>
      )}
      <p>
        Версия {step.target_revision_id}. Сохранятся исходные указания и извлечённые утверждения. Рецензенты
        проверят их заново с текущими решениями и хронологией. Запросы к моделям могут быть платными.
      </p>
      <p>
        Если изменились текст, подсказки об именах или настройки извлечения, потребуется полная проверка.
        Рукопись и канон останутся без изменений.
      </p>
      <button
        type="button"
        className="button"
        disabled={busy}
        onClick={async () => {
          if (busy) return;
          setBusy(true);
          setError('');
          key.current ??= crypto.randomUUID();
          try {
            const result = await api<Job>('/jobs', {
              ...json({
                kind: 'review',
                project_id: job.project_id,
                scene_id: job.scene_id,
                reuse_extraction_run_id: origin,
                reuse_expected_revision_id: step.target_revision_id,
              }),
              headers: { 'Idempotency-Key': key.current },
            });
            onQueued(result.id);
          } catch (e) {
            setError(e instanceof Error ? e.message : 'Не удалось запустить повторную проверку');
          } finally {
            setBusy(false);
          }
        }}
      >
        {busy ? 'Запускаем проверку…' : 'Проверить заново с этим извлечением'}
      </button>
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
