import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json, type Book } from './api';

type Chapter = { id: string; title: string; scene_ids: string[] };
type PlanningDoc = { id: string; kind: 'plan' | 'style' | 'concept' | 'summary'; title: string; approved_at: string | null };
type ExportedFile = { id: string; name: string; size: number; media_type: string; quality?: string | null };
type AutopilotRun = {
  id: string;
  project_id: string;
  book_id: string;
  status: string;
  workflow_mode: 'semi_auto' | 'batch_draft' | 'guided';
  chapter_ids: string[];
  cursor: number;
  completed_chapters: number;
  total_chapters: number;
  current_chapter_id: string | null;
  current_branch_id: string | null;
  current_campaign_id: string | null;
  current_campaign?: { id: string; status: string; cursor: number; scene_ids: string[]; job_id: string | null; reason: string | null } | null;
  book_audit_id: string | null;
  export_formats: string[];
  exported_files: ExportedFile[];
  instructions: string;
  reason: string | null;
  created_at: number;
  updated_at: number;
};
type PolicyResponse = { version: number; values: Record<string, unknown> };

const enc = encodeURIComponent;
const ACTIVE_STATUSES = new Set(['queued', 'running', 'auditing_book', 'exporting', 'pause_requested', 'cancel_requested']);
const PAUSED_STATUSES = new Set(['paused_review', 'paused_provider', 'paused_stale', 'paused_user']);

const STATUS_LABELS: Record<string, string> = {
  queued: 'В очереди',
  running: 'В работе',
  auditing_book: 'Финальный аудит книги',
  exporting: 'Сборка файлов книги',
  succeeded: 'Книга готова',
  paused_review: 'Требуется внимание автора',
  paused_provider: 'Пауза провайдера / настроек',
  paused_stale: 'Снимок устарел',
  paused_user: 'На паузе',
  pause_requested: 'Остановка…',
  cancel_requested: 'Отмена…',
  cancelled: 'Отменён',
  failed: 'Ошибка',
};

export function BookAutopilot() {
  const { id = '' } = useParams();
  const base = '/projects/' + enc(id);
  const qc = useQueryClient();

  const [bookId, setBookId] = useState('');
  const [planDocId, setPlanDocId] = useState('');
  const [scaffoldHint, setScaffoldHint] = useState('');
  const [workflowMode, setWorkflowMode] = useState<'semi_auto' | 'batch_draft' | 'guided'>('semi_auto');
  const [instructions, setInstructions] = useState('');
  const [autoAuditBook, setAutoAuditBook] = useState(true);
  const [formats, setFormats] = useState<string[]>(['epub', 'docx']);
  const [selectedChapters, setSelectedChapters] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const books = useQuery({ queryKey: ['books', id], queryFn: () => api<Book[]>(base + '/books') });
  const effectiveBook = bookId || books.data?.[0]?.id || '';

  useEffect(() => {
    if (!bookId && books.data?.[0]?.id) setBookId(books.data[0].id);
  }, [bookId, books.data]);

  useEffect(() => {
    setSelectedChapters(null);
  }, [effectiveBook]);

  const docs = useQuery({
    queryKey: ['documents', id],
    queryFn: () => api<PlanningDoc[]>(base + '/documents'),
  });
  const chapters = useQuery({
    queryKey: ['chapters', id, effectiveBook],
    queryFn: () => api<Chapter[]>(base + '/books/' + enc(effectiveBook) + '/chapters'),
    enabled: !!effectiveBook,
  });
  const policies = useQuery({
    queryKey: ['policies'],
    queryFn: () => api<PolicyResponse>('/settings/policies'),
  });
  const runs = useQuery({
    queryKey: ['book-autopilots', id, effectiveBook],
    queryFn: () => api<AutopilotRun[]>(base + '/books/' + enc(effectiveBook) + '/autopilot'),
    enabled: !!effectiveBook,
    refetchInterval: (query) => {
      const list = query.state.data;
      return Array.isArray(list) && list.some((r) => ACTIVE_STATUSES.has(r.status)) ? 4000 : false;
    },
  });

  const approvedStyle = docs.data?.find((d) => d.kind === 'style' && d.approved_at);
  const planCandidates = docs.data?.filter((d) => d.kind === 'plan' || d.kind === 'concept') ?? [];
  const latestRun = runs.data?.[0] ?? null;
  const allChapterIds = chapters.data?.map((ch) => ch.id) ?? [];
  const activeChapterIds = selectedChapters === null ? allChapterIds : selectedChapters.filter((cid) => allChapterIds.includes(cid));
  const totalScenes = chapters.data?.reduce((sum, ch) => sum + ch.scene_ids.length, 0) ?? 0;
  const isFastPolicyReady =
    policies.data?.values.mode === 'autopilot' &&
    policies.data?.values.lqe_allow_sparse_canon === true &&
    policies.data?.values.autopilot_ignore_minor_warnings === true;

  function toggleFormat(fmt: string) {
    setFormats((prev) => (prev.includes(fmt) ? prev.filter((item) => item !== fmt) : [...prev, fmt]));
  }

  function toggleChapter(chapterId: string) {
    setSelectedChapters((prev) => {
      const current = prev === null ? allChapterIds : prev;
      return current.includes(chapterId) ? current.filter((item) => item !== chapterId) : [...current, chapterId];
    });
  }

  async function enableFastAutopilotPolicy() {
    if (!policies.data) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const current = policies.data.values;
      await api('/settings/policies', json({
        ...current,
        mode: 'autopilot',
        lqe_allow_sparse_canon: true,
        autopilot_ignore_minor_warnings: true,
      }, 'PUT'));
      await qc.invalidateQueries({ queryKey: ['policies'] });
      setNotice('Профиль автоконвейера включён: режим автопилот, мягкий старт без канона и пропуск minor-предупреждений.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось обновить политику');
    } finally {
      setBusy(false);
    }
  }

  async function scaffoldBook() {
    if (!effectiveBook) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const result = await api<{ chapters: { chapter_id: string }[]; created_entities: { id: string }[] }>(
        base + '/books/' + enc(effectiveBook) + '/scaffold-plan',
        json({
          plan_document_id: planDocId || null,
          instructions: scaffoldHint,
        }),
      );
      await qc.invalidateQueries({ queryKey: ['chapters', id, effectiveBook] });
      await qc.invalidateQueries({ queryKey: ['scenes', id, effectiveBook] });
      setNotice(
        `Структура создана: глав ${result.chapters.length}, новых сущностей мира ${result.created_entities.length}. Можно запускать книгу.`,
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось нарезать план на главы и сцены');
    } finally {
      setBusy(false);
    }
  }

  async function startAutopilot() {
    if (!effectiveBook) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const payload: Record<string, unknown> = {
        workflow_mode: workflowMode,
        instructions,
        auto_audit_book: autoAuditBook,
        auto_export: formats.length > 0,
        export_formats: formats,
      };
      if (selectedChapters !== null && activeChapterIds.length > 0 && activeChapterIds.length < allChapterIds.length) {
        payload.chapter_ids = activeChapterIds;
      }
      await api<AutopilotRun>(
        base + '/books/' + enc(effectiveBook) + '/autopilot',
        json(payload),
      );
      await qc.invalidateQueries({ queryKey: ['book-autopilots', id, effectiveBook] });
      setNotice('Автопилот книги поставлен в очередь.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось запустить автопилот книги');
    } finally {
      setBusy(false);
    }
  }

  async function controlRun(autopilotId: string, action: 'pause' | 'resume' | 'cancel') {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await api<AutopilotRun>(`/book-autopilots/${enc(autopilotId)}/${action}`, { method: 'POST' });
      await qc.invalidateQueries({ queryKey: ['book-autopilots', id, effectiveBook] });
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось выполнить действие');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page">
      <Link className="back" to={base}>
        ‹ К проекту
      </Link>
      <div className="page-heading">
        <div>
          <div className="crumb">Проект / Автопилот книги</div>
          <h1>Конвейер производства книги</h1>
          <p>От утверждённого плана и стиля до готовой рукописи EPUB/DOCX с минимальным участием автора.</p>
        </div>
      </div>

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}

      <div className="project-layout">
        <section className="panel">
          <h2>1. Подготовка книги</h2>
          <label>
            Книга
            <select value={effectiveBook} onChange={(e) => setBookId(e.target.value)} disabled={busy}>
              {books.data?.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.title}
                </option>
              ))}
            </select>
          </label>
          <ul>
            <li>
              Утверждённый стиль: {approvedStyle ? `✓ ${approvedStyle.title}` : '✗ не утверждён'}
              {!approvedStyle && (
                <>
                  {' '}
                  <Link to={base + '/documents'}>Утвердить стиль</Link>
                </>
              )}
            </li>
            <li>
              Глав и сцен в книге: {chapters.data?.length ?? 0} глав / {totalScenes} сцен
            </li>
            <li>
              Профиль автоконвейера: {isFastPolicyReady ? '✓ включён' : 'ограничен (включите ниже в 1 клик)'}
            </li>
          </ul>
          {!isFastPolicyReady && policies.data && (
            <button type="button" className="button" disabled={busy} onClick={() => void enableFastAutopilotPolicy()}>
              Включить профиль быстрого автопилота
            </button>
          )}

          <hr />
          <h3>Нарезка плана на главы и сцены</h3>
          <label>
            План / концепция (опционально)
            <select value={planDocId} onChange={(e) => setPlanDocId(e.target.value)} disabled={busy}>
              <option value="">Последний утверждённый план или описание книги</option>
              {planCandidates.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.title} {d.approved_at ? '(утверждён)' : '(черновик)'}
                </option>
              ))}
            </select>
          </label>
          <label>
            Указания планировщику (жанр, число глав/сцен, темп)
            <textarea
              rows={3}
              value={scaffoldHint}
              onChange={(e) => setScaffoldHint(e.target.value)}
              placeholder="Например: 10 глав по 2–3 динамичные сцены"
              disabled={busy}
            />
          </label>
          <button
            type="button"
            className="button"
            disabled={busy || !effectiveBook}
            onClick={() => void scaffoldBook()}
          >
            Нарезать план на главы и сцены
          </button>
        </section>

        <section className="panel">
          <h2>2. Запуск конвейера</h2>
          <label>
            Режим автоматизации
            <select
              value={workflowMode}
              onChange={(e) => setWorkflowMode(e.target.value as 'semi_auto' | 'batch_draft' | 'guided')}
              disabled={busy}
            >
              <option value="semi_auto">Semi-Auto (автопереход по сценам и главам)</option>
              <option value="batch_draft">Batch-Draft (быстрые черновики по главам)</option>
              <option value="guided">Guided (пауза после каждой сцены)</option>
            </select>
          </label>
          {chapters.data && chapters.data.length > 0 && (
            <fieldset style={{ border: '1px solid var(--border)', borderRadius: 8, padding: '8px 12px', margin: '8px 0' }}>
              <legend>Главы для запуска ({activeChapterIds.length} из {chapters.data.length})</legend>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                {chapters.data.map((ch) => (
                  <label key={ch.id}>
                    <input
                      type="checkbox"
                      checked={activeChapterIds.includes(ch.id)}
                      onChange={() => toggleChapter(ch.id)}
                      disabled={busy}
                    />{' '}
                    {ch.title} ({ch.scene_ids.length} сцен)
                  </label>
                ))}
              </div>
            </fieldset>
          )}
          <label>
            Общие указания автору ИИ
            <textarea
              rows={3}
              value={instructions}
              onChange={(e) => setInstructions(e.target.value)}
              placeholder="Тон, ключевые акценты, ограничения по стилю"
              disabled={busy}
            />
          </label>
          <label>
            <input
              type="checkbox"
              checked={autoAuditBook}
              onChange={(e) => setAutoAuditBook(e.target.checked)}
              disabled={busy}
            />{' '}
            Провести финальный аудит всей книги перед сборкой
          </label>
          <div>
            <span>Автоэкспорт готовой книги: </span>
            {['epub', 'docx', 'pdf', 'md', 'txt'].map((fmt) => (
              <label key={fmt} style={{ marginRight: 12 }}>
                <input
                  type="checkbox"
                  checked={formats.includes(fmt)}
                  onChange={() => toggleFormat(fmt)}
                  disabled={busy}
                />{' '}
                {fmt.toUpperCase()}
              </label>
            ))}
          </div>
          <button
            type="button"
            className="button primary"
            disabled={busy || !effectiveBook || totalScenes === 0 || !approvedStyle || activeChapterIds.length === 0}
            onClick={() => void startAutopilot()}
          >
            Запустить производство книги
          </button>
        </section>
      </div>

      <section className="panel">
        <h2>3. Ход производства и блокеры</h2>
        {!latestRun ? (
          <p className="muted">Автопилот для этой книги ещё не запускался.</p>
        ) : (
          <div>
            <p>
              <strong>Статус:</strong> {STATUS_LABELS[latestRun.status] ?? latestRun.status} ·{' '}
              <strong>Главы:</strong> {latestRun.completed_chapters} из {latestRun.total_chapters} ·{' '}
              <strong>Режим:</strong> {latestRun.workflow_mode}
            </p>
            {latestRun.reason && (
              <p className={PAUSED_STATUSES.has(latestRun.status) ? 'error' : 'muted'} role="status">
                {latestRun.reason}
              </p>
            )}
            {latestRun.current_campaign && (
              <p className="muted">
                Текущая кампания главы: сцена{' '}
                {Math.min(latestRun.current_campaign.cursor + 1, latestRun.current_campaign.scene_ids.length)} из{' '}
                {latestRun.current_campaign.scene_ids.length} ({latestRun.current_campaign.status}){' '}
                <Link to={base + '/chapters#campaigns'}>Открыть в главах</Link>
              </p>
            )}
            <div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
              {ACTIVE_STATUSES.has(latestRun.status) && (
                <>
                  <button type="button" className="button" disabled={busy} onClick={() => void controlRun(latestRun.id, 'pause')}>
                    Пауза
                  </button>
                  <button type="button" className="button" disabled={busy} onClick={() => void controlRun(latestRun.id, 'cancel')}>
                    Отменить
                  </button>
                </>
              )}
              {PAUSED_STATUSES.has(latestRun.status) && (
                <>
                  <button type="button" className="button primary" disabled={busy} onClick={() => void controlRun(latestRun.id, 'resume')}>
                    Продолжить автопилот
                  </button>
                  <button type="button" className="button" disabled={busy} onClick={() => void controlRun(latestRun.id, 'cancel')}>
                    Отменить
                  </button>
                </>
              )}
            </div>

            {latestRun.exported_files.length > 0 && (
              <div style={{ marginTop: 16 }}>
                <h3>Готовые файлы книги</h3>
                <ul>
                  {latestRun.exported_files.map((f) => (
                    <li key={f.id}>
                      <a href={`/api/v1/projects/${enc(id)}/files/${enc(f.id)}`} download={f.name}>
                        Скачать {f.name}
                      </a>{' '}
                      ({Math.max(1, Math.round(f.size / 1024))} КБ)
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
