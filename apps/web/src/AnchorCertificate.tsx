import { useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';

export type Certificate = { id: string; task_id: string; source_canon_head_id: string; certificate_sha256: string; current: boolean };

export function AnchorCertificate({ project, scene, taskId, allowed, snapshotHash, sourceCanonHead, certificate }: {
  project: string; scene: string; taskId: string; allowed: boolean; snapshotHash?: string;
  sourceCanonHead?: string | null; certificate?: Certificate | null;
}) {
  const queryClient = useQueryClient();
  const [created, setCreated] = useState<Certificate | null>(null);
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false);
  const [error, setError] = useState('');
  const shown = certificate || created;
  if (!shown && !allowed) return null;
  const path = `/projects/${encodeURIComponent(project)}/scenes/${encodeURIComponent(scene)}/anchor-disclosures/${encodeURIComponent(taskId)}/local-certificate`;
  async function submit() {
    if (busy || submitting.current || !allowed || !snapshotHash || !sourceCanonHead) return;
    submitting.current = true; setBusy(true); setError('');
    try {
      const result = await api<Certificate>(path, json({expected_snapshot_hash:snapshotHash, expected_canon_head_id:sourceCanonHead}));
      setCreated(result);
      void queryClient.invalidateQueries({queryKey: ['anchor-disclosure-preview', project, scene]});
    } catch (e) { setError(e instanceof Error ? e.message : 'Не удалось сохранить сертификат'); }
    finally { submitting.current = false; setBusy(false); }
  }
  return <section aria-label="Локальный сертификат сверки">
    <p>Сертификат сохраняет подтверждение этого факта для сцены при совместимых изменениях канона. Это не готовность книги к публикации; новых запросов к моделям не будет.</p>
    {shown ? <p role="status">{shown.current ? 'Сертификат актуален.' : 'Сертификат не актуален.'} Отпечаток: <code>{shown.certificate_sha256}</code></p> :
      <button type="button" className="button" disabled={busy || !snapshotHash || !sourceCanonHead} onClick={() => void submit()}>
        {busy ? 'Сохраняем…' : 'Сохранить локальный сертификат'}
      </button>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
