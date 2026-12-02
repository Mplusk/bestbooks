import { useEffect } from 'react';
import { useQueryClient } from '@tanstack/react-query';

const active = new Set(['queued', 'running', 'pause_requested', 'cancel_requested']);

// Events are hints to refresh the authoritative snapshot: replay and reconnects
// can otherwise append a delta already present in preview a second time.
export function JobPreview({ id, status, preview }: { id: string; status: string; preview?: string | null }) {
  const client = useQueryClient();
  useEffect(() => {
    if (!id || !active.has(status)) return;
    const source = new EventSource(`/api/v1/jobs/${encodeURIComponent(id)}/events`);
    let timer: ReturnType<typeof setTimeout> | undefined;
    const refresh = () => {
      if (timer) return;
      timer = setTimeout(() => {
        timer = undefined;
        void client.invalidateQueries({ queryKey: ['job', id] });
        void client.invalidateQueries({ queryKey: ['jobs'] });
      }, 300);
    };
    source.onmessage = refresh;
    source.onopen = refresh;
    return () => {
      source.close();
      if (timer) clearTimeout(timer);
    };
  }, [client, id, status]);
  return preview ? (
    <div className="job-preview">
      <h4>Текущий фрагмент</h4>
      <p className="muted">Предварительный текст; работа может быть не завершена.</p>
      <pre>{preview}</pre>
    </div>
  ) : null;
}
