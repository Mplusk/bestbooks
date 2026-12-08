import { BranchChapter } from './BranchChapter';
import { ChapterQuality } from './ChapterQuality';
import { RevisionPlans } from './RevisionPlans';
import { ChapterDashboard } from './ChapterDashboard';
import { SeriesDrift } from './SeriesDrift';
import { TextSuggestions } from './TextSuggestions';
import { useEffect, useRef, useState } from 'react';
import { Link, useLocation, useParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json, type Book, type Scene } from './api';
import { jobStatus } from './jobStatus';
type Chapter = { id: string; title: string; scene_ids: string[] };
type Campaign = {
  id: string;
  chapter_id: string;
  scene_ids: string[];
  cursor: number;
  status: string;
  reason: string | null;
  job_id: string | null;
  workflow_mode?: string;
  batch_context_required?: boolean | null;
  soft_warnings?: { scene_id: string; revision_id: string; run_id: string; report_id: string;
    severity: string; category: string; quote: string; message: string; suggestion: string;
    reviewer_role?: 'quality' | 'quality_verifier' }[];
  soft_warnings_state?: 'recorded' | 'unavailable' | null;
};
type Audit = {
  status: string;
  scene_count: number;
  reason: string;
  not_run: string[];
  unaccepted_scene_ids: string[];
};
const enc = encodeURIComponent;
export function Chapters() {
  const { id = '' } = useParams();
  const location = useLocation();
  const base = '/projects/' + enc(id);
  const qc = useQueryClient();
  const [book, setBook] = useState(''),
    [branchId, setBranchId] = useState(''),
    [title, setTitle] = useState(''),
    [selected, setSelected] = useState(''),
    [chosen, setChosen] = useState<string[]>([]),
    [kind, setKind] = useState('write'),
    [workflowMode, setWorkflowMode] = useState<'guided' | 'semi_auto' | 'batch_draft'>('guided'),
    [instructions, setInstructions] = useState(''),
    [audit, setAudit] = useState<Audit | null>(null),
    [batch, setBatch] = useState<{chapter_id:string; title:string; status:string; error?:string}[]>([]),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false);
  const key = useRef(crypto.randomUUID());
  const books = useQuery({ queryKey: ['books', id], queryFn: () => api<Book[]>(base + '/books') });
  const scenes = useQuery({
    queryKey: ['scenes', id, book],
    queryFn: () => api<Scene[]>(base + '/books/' + enc(book) + '/scenes'),
    enabled: !!book,
  });
  const chapters = useQuery({
    queryKey: ['chapters', id, book],
    queryFn: () => api<Chapter[]>(base + '/books/' + enc(book) + '/chapters'),
    enabled: !!book,
  });
  const campaigns = useQuery({
    queryKey: ['campaigns', id],
    queryFn: () => api<Campaign[]>('/campaigns?project_id=' + enc(id)),
    refetchInterval: 5000,
  });
  useEffect(() => {
    if (location.hash === '#campaigns' && !campaigns.isLoading)
      document.getElementById('campaigns')?.scrollIntoView?.({ block: 'start' });
  }, [location.hash, campaigns.isLoading]);
  const current = chapters.data?.find((c) => c.id === selected);
  const orderedChosen = current?.scene_ids.filter((s) => chosen.includes(s)) ?? [];
  const selectionStart = current && orderedChosen.length ? current.scene_ids.indexOf(orderedChosen[0]) : -1;
  const contiguous = !current || orderedChosen.every((s, i) => current.scene_ids[selectionStart + i] === s);
  const name = (sid: string) => scenes.data?.find((s) => s.id === sid)?.title ?? 'Недоступная сцена';
  async function request(path: string, body: unknown, method = 'POST', headers?: HeadersInit) {
    setError('');
    setBusy(true);
    try {
      const result = await api<unknown>(path, { ...json(body, method), headers });
      await Promise.all([
        qc.invalidateQueries({ queryKey: ['chapters', id, book] }),
        qc.invalidateQueries({ queryKey: ['campaigns', id] }),
      ]);
      return result;
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Операция не выполнена');
      return null;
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
          <div className="crumb">Проект / Главы</div>
          <h1>Главы и кампании</h1>
          <p>Свяжите сцены с главой и задайте ограниченный диапазон работы.</p>
        </div>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {books.data && !books.error && <SeriesDrift key={id} project={id} books={books.data} />}
      {book && chapters.data?.length ? <ChapterDashboard key={book} base={base} book={book}
        chapters={chapters.data} scenes={scenes.error ? [] : scenes.data ?? []}
        refresh={() => Promise.all([scenes.refetch(), chapters.refetch()])}
        select={chapter => {setSelected(chapter);setChosen([]);setAudit(null);}} /> : null}
      <div className="project-layout">
        <section className="panel">
          <h2>Главы</h2>
          <label>
            Книга
            <select
              value={book}
              onChange={(e) => {
                setBook(e.target.value);
                setBatch([]);
                setSelected('');
                setChosen([]);
              }}
            >
              <option value="">Выберите книгу</option>
              {books.data?.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.title}
                </option>
              ))}
            </select>
          </label>
          {Boolean(chapters.data?.length) && <>
            <button className="button" disabled={busy} onClick={async()=>{
              setBatch([]);
              const result = await request(base+'/books/'+enc(book)+'/chapter-quality',{}) as {chapters:typeof batch}|null;
              if (result) {
                setBatch(result.chapters);
                await qc.invalidateQueries({queryKey:['chapter-quality']});
              }
            }}>Оценить все главы книги</button>
            <p className="muted">Каждая глава без актуальной положительной оценки потребует отдельного вызова модели. Выберите главу, чтобы увидеть результат.</p>
            {batch.length>0 && <details open><summary>Итог постановки в очередь</summary>
              {batch.map(row=><p key={row.chapter_id}>{row.title} · {row.error || (row.status==='PASS'?'уже проверена':'передана на проверку')}</p>)}
            </details>}
          </>}
          {chapters.isLoading && book ? (
            <p>Загрузка…</p>
          ) : chapters.error ? (
            <p className="error">Не удалось загрузить главы.</p>
          ) : (
            chapters.data?.map((c) => (
              <button
                key={c.id}
                className={'book-row ' + (selected === c.id ? 'active' : '')}
                onClick={() => {
                  setSelected(c.id);
                  setChosen([]);
                  setAudit(null);
                }}
              >
                {c.title}
                <span>Сцен: {c.scene_ids.length}</span>
              </button>
            ))
          )}
          {book && (
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                const result = await request(base + '/books/' + enc(book) + '/chapters', { title });
                if (result) setTitle('');
              }}
            >
              <label>
                Название новой главы
                <input required value={title} onChange={(e) => setTitle(e.target.value)} />
              </label>
              <TextSuggestions projectId={id} bookId={book} field="Название главы" value={title} onSelect={setTitle} maxLength={300} />
              <button className="button" disabled={busy}>
                Создать главу
              </button>
            </form>
          )}
        </section>
        <section className="panel">
          <h2>Сцены главы</h2>
          {!current ? (
            <p className="muted">Выберите главу.</p>
          ) : (
            <>
              <p className="muted">{current.title}</p>
              {current.scene_ids.map((sid) => (
                <div className="chapter-scene" key={sid}>
                  <span>{name(sid)}</span>
                  <button
                    className="button"
                    disabled={busy}
                    onClick={() => {
                      if (window.confirm('Убрать сцену из главы? Её текст останется в книге.'))
                        void request(
                          base + '/chapters/' + enc(current.id) + '/scenes/' + enc(sid),
                          {},
                          'DELETE',
                        );
                    }}
                  >
                    Убрать
                  </button>
                </div>
              ))}
              <label>
                Добавить сцену
                <select
                  value=""
                  onChange={(e) => {
                    if (e.target.value)
                      void request(base + '/chapters/' + enc(current.id) + '/scenes', {
                        scene_id: e.target.value,
                        order: current.scene_ids.length,
                      });
                  }}
                >
                  <option value="">Выберите сцену</option>
                  {scenes.data
                    ?.filter((s) => !current.scene_ids.includes(s.id))
                    .map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.title}
                      </option>
                    ))}
                </select>
              </label>
              <p className="muted">Проверка главы отправляет её текст и контекст двум моделям. Возможны платные запросы.</p>
              <button
                className="button"
                disabled={busy}
                onClick={async () => {
                  const r = await request(base + '/chapters/' + enc(current.id) + '/audit', {});
                  if (r) setAudit(r as Audit);
                }}
              >
                Проверить главу
              </button>
              {audit && (
                <div className="notice">
                  <strong>Аудит: {jobStatus(audit.status)}</strong>
                  <p>{audit.reason}</p>
                  {!!audit.not_run.length && <details><summary>Что не удалось проверить</summary><p>{audit.not_run.join(', ')}</p></details>}
                </div>
              )}
              <ChapterQuality key={current.id} base={base} chapterId={current.id} sceneIds={current.scene_ids} />
              <RevisionPlans key={'plans-' + current.id} path={base + '/chapters/' + enc(current.id) + '/revision-plans'} />
              <BranchChapter
                projectId={id}
                chapterId={current.id}
                sceneIds={current.scene_ids}
                branchId={branchId}
                onBranch={(value) => { setBranchId(value); if (!value) setWorkflowMode('guided'); }}
              />
              <div className="campaign-form">
                <h3>Последовательная работа над главой</h3>
                <p className="muted">
                  {branchId
                    ? 'Рабочая ветка: время, порядок чтения и слой должны быть заданы; перенос в основу подтверждается отдельно.'
                    : 'Работа в основной ветке: переход требует принятия сцены автором.'}
                </p>
                <label>
                  Режим работы
                  <select value={workflowMode} onChange={(e) => {
                    const mode = e.target.value as typeof workflowMode;
                    setWorkflowMode(mode);
                    if (mode === 'batch_draft') setKind('write');
                  }}>
                    <option value="guided">С участием автора</option>
                    <option value="semi_auto" disabled={!branchId}>Полуавтоматический — рабочая ветка</option>
                    <option value="batch_draft" disabled={!branchId}>Пакетный черновик — рабочая ветка</option>
                  </select>
                </label>
                <p className="muted">{workflowMode === 'guided'
                  ? 'После успешной сцены кампания остановится и будет ждать вашего подтверждения продолжения.'
                  : workflowMode === 'semi_auto'
                    ? 'Кампания продолжится автоматически после успешных проверок при действующей квалификации моделей для этой книги. При неопределённости кампания остановится.'
                    : 'Пустые сцены создаются по очереди в рабочей ветке, мягкие замечания собираются в конце. Черновики не принимаются автоматически.'}</p>
                {workflowMode === 'batch_draft' && <p className="muted">Нужна действующая квалификация моделей для этой книги. Для передачи контекста предыдущего черновика требуется его проверка двумя моделями. Связность главы проверяется при аудите. После отмены или завершения кампании её можно сохранить в архив с доказательствами.</p>}
                <p className="muted">Выберите до 20 последовательных сцен. Условия перехода и проверки зависят от выбранной ветки и режима.</p>
                <p className="muted">Работа использует назначенные модели и может потребовать платных вызовов. При ошибке, изменении данных или неполной проверке процесс остановится.</p>
                <button type="button" className="button" disabled={!current.scene_ids.length || current.scene_ids.length > 20}
                  onClick={() => setChosen(chosen.length === current.scene_ids.length ? [] : [...current.scene_ids])}>
                  {chosen.length === current.scene_ids.length && chosen.length ? 'Снять выбор' : 'Выбрать все сцены главы'}
                </button>
                {!contiguous && <p role="alert">Выберите непрерывный диапазон сцен без пропусков.</p>}
                {current.scene_ids.map((sid) => (
                  <label className="check-line" key={sid}>
                    <input
                      type="checkbox"
                      checked={chosen.includes(sid)}
                      onChange={(e) =>
                        setChosen(e.target.checked ? [...chosen, sid] : chosen.filter((x) => x !== sid))
                      }
                    />
                    {name(sid)}
                  </label>
                ))}
                <label>
                  Задача
                  <select value={kind} onChange={(e) => setKind(e.target.value)}>
                    <option value="write">Написать или отредактировать</option>
                    <option value="review" disabled={workflowMode === 'batch_draft'}>Проверить</option>
                  </select>
                </label>
                <label>
                  Указания
                  <textarea rows={3} value={instructions} onChange={(e) => setInstructions(e.target.value)} />
                </label>
                <button
                  className="button primary"
                  disabled={busy || !chosen.length || chosen.length > 20 || !contiguous}
                  onClick={async () => {
                    const ordered = current.scene_ids.filter((s) => chosen.includes(s));
                    const r = await request(
                      '/campaigns',
                      {
                        project_id: id,
                        chapter_id: current.id,
                        branch_id: branchId || null,
                        scene_ids: ordered,
                        kind,
                        instructions,
                        workflow_mode: workflowMode,
                      },
                      'POST',
                      { 'Idempotency-Key': key.current },
                    );
                    if (r) {
                      key.current = crypto.randomUUID();
                      setChosen([]);
                    }
                  }}
                >
                  Начать последовательную работу
                </button>
              </div>
            </>
          )}
        </section>
      </div>
      <section id="campaigns" className="panel campaign-history">
        <h2>Запуски кампаний</h2>
        {campaigns.error ? (
          <p className="error">Не удалось загрузить кампании.</p>
        ) : campaigns.data?.length ? (
          campaigns.data.map((c) => (
            <article className="document-row" key={c.id}>
              <strong>
                {c.status === 'needs_audit' ? 'Нужна проверка главы' : c.status === 'accepted' ? 'Глава принята' : jobStatus(c.status)} · обработано {c.cursor} из {c.scene_ids.length}
              </strong>
              <p>Режим: {c.workflow_mode === 'guided' ? 'С участием автора' : c.workflow_mode === 'semi_auto' ? 'Полуавтоматический' : c.workflow_mode === 'batch_draft' ? 'Пакетный черновик' : 'Не указан в данных запуска'}</p>
              {c.workflow_mode === 'batch_draft' && typeof c.batch_context_required === 'boolean' && <p>{c.batch_context_required
                ? 'Перед передачей контекста каждый предыдущий черновик проверяют две модели.'
                : 'Кампания пишет сцены по отдельности. Связность главы проверяется при аудите.'}</p>}
              {c.reason && <p>{c.reason}</p>}
              {c.workflow_mode === 'batch_draft' && c.soft_warnings_state === 'unavailable' && (
                <p role="alert">Не удалось подтвердить сохранённые предупреждения: связанная сцена или проверка изменилась.</p>
              )}
              {c.workflow_mode === 'batch_draft' && !!c.soft_warnings?.length && (
                <details>
                  <summary>Предупреждения для рассмотрения: {c.soft_warnings.length}</summary>
                  <p>Замечания сохранены для указанных версий сцен. После изменений их нужно проверить заново.</p>
                  {c.soft_warnings.map((warning, index) => (
                    <article key={warning.report_id + ':' + index}>
                      {warning.reviewer_role && <p>{warning.reviewer_role === 'quality' ? 'Литературный критик' : 'Независимый литературный проверяющий'}</p>}
                      <blockquote>{warning.quote}</blockquote>
                      <p>{warning.message}</p>
                      {warning.suggestion && <p>Предложение: {warning.suggestion}</p>}
                      <Link className="plain-link" to={'/runs?project=' + enc(id) + '&run=' + enc(warning.run_id) + '#task-details'}>Открыть проверку →</Link>
                    </article>
                  ))}
                </details>
              )}
              {c.job_id && (
                <Link className="plain-link" to={'/runs?project=' + enc(id) + '&run=' + enc(c.job_id) + '#task-details'}>
                  Открыть текущую задачу →
                </Link>
              )}
              <div className="row-actions">
                {(c.status === 'queued' || c.status === 'running') && (
                  <button
                    className="button"
                    onClick={() => void request('/campaigns/' + enc(c.id) + '/pause', {})}
                  >
                    Пауза
                  </button>
                )}
                {['paused_user', 'paused_provider', 'paused_review'].includes(c.status) && (
                  <button
                    className="button"
                    onClick={() => void request('/campaigns/' + enc(c.id) + '/resume', {})}
                  >
                    Продолжить
                  </button>
                )}
                {!['cancelled', 'needs_audit', 'accepted'].includes(c.status) && (
                  <button
                    className="button"
                    onClick={() => void request('/campaigns/' + enc(c.id) + '/cancel', {})}
                  >
                    Остановить
                  </button>
                )}
              </div>
            </article>
          ))
        ) : (
          <p className="muted">Запусков пока нет.</p>
        )}
      </section>
    </div>
  );
}
