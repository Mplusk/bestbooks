import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';

type Finding = { criterion: string; severity: string; quote: string; explanation: string; recommendation: string };
type History = { id: string; scene_id: string; current: string; branch: string | null;
  issues: (Finding & { id: string; revision_id: string; step: number })[];
  decisions: { id: string; target: string }[] };

/** Resolve the server's finding ID; never infer or manufacture an author decision. */
export function FindingIntentAction({ project, book, scene, run, revision, step, finding }: {
  project: string; book: string; scene: string; run: string; revision: string; step: number; finding: Finding;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const client = useQueryClient();
  const base = `/projects/${encodeURIComponent(project)}/books/${encodeURIComponent(book)}`;
  const history = useQuery({ queryKey: ['literary-history', base], queryFn: () => api<History[]>(base + '/lqe/history'), enabled: open, retry: false });
  const matches = (history.data || []).filter(row => row.id === run && row.scene_id === scene && !row.branch && row.current === revision)
    .flatMap(row => (row.issues || []).filter(item => item.revision_id === revision && item.step === step
      && item.criterion === finding.criterion && item.severity === finding.severity && item.quote === finding.quote
      && item.explanation === finding.explanation && item.recommendation === finding.recommendation).map(item => ({ row, item })));
  const match = matches.length === 1 ? matches[0] : null;
  const latest = match?.row.decisions.filter(decision => decision.target === match.item.id).at(-1)?.id ?? null;
  return <details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Оставить по замыслу автора</summary>
    <p>Это авторская отметка для конкретного замечания. Она не изменяет текст или канон и не снимает проверки допуска.</p>
    {history.isLoading && <p>Сверяем замечание и версию…</p>}
    {history.isError && <p role="alert">Не удалось загрузить историю. Решение не записано.</p>}
    {history.data && !match && <p>Не удалось однозначно связать замечание с текущей версией. Откройте историю оценок и проверьте её заново.</p>}
    {match && <form onSubmit={async event => {
      event.preventDefault();
      if (busy) return;
      const reason = String(new FormData(event.currentTarget).get('reason') || '');
      if (!reason.trim()) return;
      setBusy(true); setMessage('');
      try {
        await api(`/projects/${encodeURIComponent(project)}/scenes/${encodeURIComponent(scene)}/lqe/${encodeURIComponent(run)}/decisions`, json({
          target: match.item.id, revision_id: revision, expected_current_revision: revision,
          previous_id: latest, action: 'accept_as_is', reason,
        }));
        setMessage('Отметка сохранена. Проверки и условия допуска не изменились.');
        await client.invalidateQueries({ queryKey: ['literary-history', base] });
      } catch (error) {
        setMessage(error instanceof Error ? error.message : 'Не удалось сохранить решение.');
      } finally { setBusy(false); }
    }}>
      <label>Почему этот приём важен <input required name="reason" maxLength={2000} /></label>
      <button type="submit" className="button" disabled={busy}>Сохранить отметку автора</button>
    </form>}
    {message && <p role="status">{message}</p>}
  </details>;
}
