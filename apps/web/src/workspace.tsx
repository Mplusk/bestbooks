import { HistoricalSources } from './HistoricalSources';
import { BatchScenes } from './BatchScenes';
import { specialistRoles } from './specialistRoles';
import { ProjectArchive, ImportArchive } from './PortableArchive';
import { ProjectFollowups } from './ProjectFollowups';
import { RecentActivity } from './RecentActivity';
import { RunOverride } from './RunOverride';
import type { Binding } from './api';
import { JobPreview } from './JobPreview';
import { RecheckExtraction } from './RecheckExtraction';
import { RegressionReport, QualityReport, StepReason } from './RegressionReport';
import { ExtractionDecisions } from './ExtractionDecisions';
import { WorldObservations } from './WorldObservations';
import { TextSuggestions } from './TextSuggestions';
import { availableJobActions, jobStatus } from './jobStatus';
import { TaskGuidance } from './TaskGuidance';
import { TaskModelTrace } from './TaskModelTrace';
import { TaskStageGraph } from './TaskStageGraph';
import { InplaceContinuation } from './InplaceContinuation';
import { BatchWriterRecovery } from './BatchWriterRecovery';
import { BatchDisclosureRecovery } from './BatchDisclosureRecovery';
import { TaskUsageSummary } from './TaskUsageSummary';
import { CorrectionIssueHistory } from './CorrectionIssueHistory';
import { ProjectDescription } from './ProjectDescription';
import { ProposalReport } from './ProposalReport';
import { BookProgress } from './BookProgress';
import { BookAutopilot } from './BookAutopilot';
import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link, NavLink, Navigate, Route, Routes, useLocation, useNavigate, useParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import * as Dialog from '@radix-ui/react-dialog';
import {
  BookOpen,
  BookText,
  ChevronLeft,
  FileText,
  Library,
  LogOut,
  Menu,
  Plus,
  Settings2,
  X,
  Clock,
} from 'lucide-react';
import {
  api,
  json,
  setCsrf,
  allModels,
  type Session,
  type Project,
  type Book,
  type Scene,
  type Fact,
  type Provider,
  type Routing,
  type Job,
} from './api';
import { Transfers } from './Transfers';
import { Documents } from './Documents';
import { ModelProbe } from './ModelProbe';
import { providerOptions } from './providerOptions';
import { WorldPanel } from './WorldPanel';
import { RichScene } from './RichScene';
import { Branches } from './Branches';
import { Chapters } from './Chapters';
import { SourceSearch } from './SourceSearch';
import { BookReleases } from './BookReleases';
import { CanonChanges } from './CanonChanges';
import { SystemStatus } from './SystemStatus';
import { EditorialSettings } from './EditorialSettings';
import { RotateKey } from './RotateKey';
import { RoutingRoles } from './RoutingRoles';
import { ProjectWizard, type WizardResult } from './ProjectWizard';
import { queryClient } from './query';
const err = (error: unknown) =>
  error instanceof Error
    ? error.message
    : typeof error === 'string'
      ? error
      : 'Не удалось выполнить действие';
const urlId = (id: string) => encodeURIComponent(id);
function Button({ children, ...props }: React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button {...props} className={`button ${props.className ?? ''}`}>
      {children}
    </button>
  );
}
function ErrorBox({ error }: { error: unknown }) {
  return (
    <div className="error" role="alert">
      {err(error)}
    </div>
  );
}
function Loading() {
  return (
    <p className="muted" role="status">
      Загрузка…
    </p>
  );
}
function Empty({ title, text, children }: { title: string; text: string; children?: React.ReactNode }) {
  return (
    <div className="empty">
      <BookOpen size={23} />
      <h3>{title}</h3>
      <p>{text}</p>
      {children}
    </div>
  );
}
function Modal({
  label,
  children,
  title,
}: {
  label: React.ReactNode;
  children: React.ReactNode;
  title: string;
}) {
  return (
    <Dialog.Root>
      <Dialog.Trigger asChild>
        <Button className="primary">{label}</Button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="overlay" />
        <Dialog.Content className="dialog">
          <div className="dialog-head">
            <Dialog.Title>{title}</Dialog.Title>
            <Dialog.Close className="icon" aria-label="Закрыть">
              <X size={18} />
            </Dialog.Close>
          </div>
          {children}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function Shell({ session }: { session: Session }) {
  const [open, setOpen] = useState(false);
  const nav = useNavigate();
  const { search } = useLocation();
  const logout = async () => {
    try {
      await api('/auth/logout', json({}));
      setCsrf('');
      queryClient.clear();
      nav('/login');
    } catch (e) {
      window.alert(err(e));
    }
  };
  const links = [
    ['/library', 'Библиотека', Library],
    ['/runs', 'Задачи', Clock],
    ['/settings/ai', 'Настройки ИИ', Settings2],
    ['/settings/system', 'Состояние системы', Settings2],
    ['/settings/editorial', 'Параметры работы', Settings2],
  ] as const;
  return (
    <div className="app-shell">
      <header className="mobile-header">
        <button
          className="icon"
          onClick={() => setOpen(!open)}
          aria-label="Открыть меню"
          aria-expanded={open}
        >
          <Menu />
        </button>
        <strong>BookFactory</strong>
      </header>
      <aside className={`sidebar ${open ? 'open' : ''}`}>
        <div className="sidebar-head">
          <Link to="/library" className="brand">
            <BookOpen size={21} />
            <span>BookFactory</span>
          </Link>
          <button className="icon close-menu" onClick={() => setOpen(false)} aria-label="Закрыть меню">
            <X />
          </button>
        </div>
        <div className="workspace-label">Рабочее пространство</div>
        <nav aria-label="Основная навигация">
          {links.map(([href, label, Icon]) => (
            <NavLink
              key={href}
              to={href}
              onClick={() => setOpen(false)}
              className={({ isActive }) => 'nav-link ' + (isActive ? 'active' : '')}
            >
              <Icon size={17} />
              {label}
            </NavLink>
          ))}
        </nav>
        <div className="side-bottom">
          <div className="account">
            <span className="avatar">{session.email[0]?.toUpperCase()}</span>
            <div>
              <strong>Мастерская</strong>
              <small>{session.email}</small>
            </div>
          </div>
          <button className="logout" onClick={logout}>
            <LogOut size={16} /> Выйти
          </button>
        </div>
      </aside>
      {open && (
        <button className="mobile-backdrop" onClick={() => setOpen(false)} aria-label="Закрыть меню" />
      )}
      <main className="main">
        <RecentActivity />
        <Routes>
          <Route path="/" element={<Navigate to="/library" replace />} />
          <Route path="/login" element={<Navigate to="/library" replace />} />
          <Route path="/library" element={<LibraryPage />} />
          <Route path="/projects/:id" element={<ProjectPage />} />
          <Route path="/projects/:id/documents" element={<Documents />} />
          <Route path="/projects/:id/world" element={<WorldPage />} />
          <Route path="/projects/:id/branches" element={<Branches />} />
          <Route path="/projects/:id/chapters" element={<Chapters />} />
          <Route path="/projects/:id/autopilot" element={<BookAutopilot />} />
          <Route path="/projects/:id/scenes/:sceneId" element={<ScenePage />} />
          <Route path="/settings/ai" element={<AISettings key={search} search={search} />} />
          <Route path="/settings/system" element={<SystemStatus />} />
          <Route path="/settings/editorial" element={<EditorialSettings />} />
          <Route path="/runs" element={<RunsPage />} />
          <Route path="*" element={<NotFound />} />
        </Routes>
      </main>
    </div>
  );
}
function WorldPage() {
  const { id = '' } = useParams();
  return (
    <div className="page">
      <Link className="back" to={'/projects/' + urlId(id)}>
        ‹ К проекту
      </Link>
      <WorldPanel projectId={id} />
      <div className="search-panel">
        <CanonChanges projectId={id} />
      </div>
      <div className="search-panel">
        <SourceSearch projectId={id} />
      </div>
      <div className="search-panel">
        <ProjectFollowups projectId={id} />
      </div>
    </div>
  );
}
function NotFound() {
  return (
    <Empty title="Страница не найдена" text="Проверьте адрес или вернитесь в библиотеку.">
      <Link to="/library">Открыть библиотеку</Link>
    </Empty>
  );
}
function ProjectForm() {
  const client = useQueryClient();
  const nav = useNavigate();
  return (
    <ProjectWizard
      create={async (value: WizardResult) => {
        const project = await api<Project>('/projects', json(value));
        await client.invalidateQueries({ queryKey: ['projects'] });
        nav('/projects/' + urlId(project.id));
      }}
    />
  );
}
function LibraryPage() {
  const q = useQuery({ queryKey: ['projects'], queryFn: () => api<Project[]>('/projects') });
  const [search, setSearch] = useState('');
  const projects = (q.data ?? []).filter((p) =>
    (p.title + ' ' + p.description).toLocaleLowerCase().includes(search.toLocaleLowerCase()),
  );
  return (
    <div className="page">
      <div className="page-heading">
        <div>
          <div className="crumb">Мастерская / Библиотека</div>
          <h1>Библиотека</h1>
          <p>Все ваши истории и миры в одном месте.</p>
        </div>
        <Modal
          title="Новый проект"
          label={
            <>
              <Plus size={16} /> Создать проект
            </>
          }
        >
          <ProjectForm />
        </Modal>
      </div>
      <div className="library-layout">
        <section className="panel library-panel">
          <div className="section-head">
            <div>
              <h2>Ваши проекты</h2>
              <p>От первой заметки до готовой рукописи</p>
            </div>
            {q.data && <span className="count">{q.data.length}</span>}
          </div>
          <label className="sr-only" htmlFor="search">
            Поиск проектов
          </label>
          <input
            id="search"
            className="search"
            placeholder="Поиск по названию или идее"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          {q.isLoading ? (
            <Loading />
          ) : q.error ? (
            <ErrorBox error={q.error} />
          ) : projects.length === 0 ? (
            <Empty
              title={search ? 'Ничего не найдено' : 'Здесь начнётся ваша история'}
              text={
                search
                  ? 'Попробуйте изменить запрос.'
                  : 'Создайте первый проект, чтобы собрать книги, сцены и факты мира.'
              }
            />
          ) : (
            <div className="project-list">
              {projects.map((p, i) => (
                <Link className="project-row" to={'/projects/' + urlId(p.id)} key={p.id}>
                  <div className={'book-cover cover-' + (i % 3)}>
                    <BookText size={22} />
                  </div>
                  <div className="project-info">
                    <strong>{p.title}</strong>
                    <p>{p.description || 'Описание ещё не добавлено'}</p>
                    <small>{p.status || 'Проект'}</small>
                  </div>
                  <span className="arrow">↗</span>
                </Link>
              ))}
            </div>
          )}
          <ImportArchive />
        </section>
        <aside className="library-aside">
          <div className="aside-block">
            <span className="aside-icon">
              <FileText size={18} />
            </span>
            <h2>От идеи к рукописи</h2>
            <p>Соберите книги и сцены, сохраните факты мира и возвращайтесь к тексту в любое время.</p>
          </div>
          <div className="aside-block aside-guidance">
            <h3>С чего начать</h3>
            <ol>
              <li>
                <b>Создайте проект</b>
                <span>Запишите название и главную идею.</span>
              </li>
              <li>
                <b>Добавьте книгу и сцену</b>
                <span>Начните писать в редакторе.</span>
              </li>
              <li>
                <b>Сохраните канон</b>
                <span>Зафиксируйте важные детали мира.</span>
              </li>
            </ol>
          </div>
          <Link className="plain-link" to="/settings/ai">
            Подключения и модели ИИ <span>→</span>
          </Link>
        </aside>
      </div>
    </div>
  );
}
function CreateNamed({
  label,
  description,
  onCreate,
  projectId,
  bookId,
}: {
  label: string;
  description: string;
  onCreate: (title: string) => Promise<void>;
  projectId: string;
  bookId?: string;
}) {
  const [title, setTitle] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  return (
    <form
      className="inline-form"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError('');
        try {
          await onCreate(title);
          setTitle('');
        } catch (e) {
          setError(err(e));
        } finally {
          setBusy(false);
        }
      }}
    >
      <label className="sr-only" htmlFor={'new-' + label}>
        {label}
      </label>
      <input
        id={'new-' + label}
        value={title}
        required
        onChange={(e) => setTitle(e.target.value)}
        placeholder={description}
      />
      <Button disabled={busy} type="submit">
        <Plus size={16} /> {label}
      </Button>
      <TextSuggestions projectId={projectId} bookId={bookId} field={description} value={title} onSelect={setTitle} maxLength={300} />
      {Boolean(error) && <ErrorBox error={error} />}
    </form>
  );
}
function ProjectPage() {
  const { id = '' } = useParams();
  const route = useLocation();
  const project = useQuery({
    queryKey: ['project', id],
    queryFn: () => api<Project>('/projects/' + urlId(id)),
  });
  const books = useQuery({
    queryKey: ['books', id],
    queryFn: () => api<Book[]>('/projects/' + urlId(id) + '/books'),
  });
  const facts = useQuery({
    queryKey: ['facts', id],
    queryFn: () => api<Fact[]>('/projects/' + urlId(id) + '/facts'),
  });
  const client = useQueryClient();
  const [bookId, setBookId] = useState(() => new URLSearchParams(location.search).get('book') ?? '');
  const [tab, setTab] = useState<'books' | 'facts'>('books');
  const [subject, setSubject] = useState('');
  const [predicate, setPredicate] = useState('');
  const [value, setValue] = useState('');
  const [error, setError] = useState('');
  const effectiveBook = books.data?.some((book) => book.id === bookId) ? bookId : books.data?.[0]?.id || '';
  const projectReady = !!project.data && !project.error;
  useEffect(() => {
    const requested = new URLSearchParams(route.search).get('book');
    if (requested) setBookId(requested);
  }, [route.search]);
  useEffect(() => {
    if (projectReady && effectiveBook && tab === 'books' && (route.hash === '#book-progress' || route.hash === '#book-release')) {
      document.getElementById(route.hash.slice(1))?.scrollIntoView?.();
    }
  }, [effectiveBook, projectReady, route.hash, route.key, tab]);
  function selectBook(next: string) {
    setBookId(next);
    const url = new URL(window.location.href);
    url.searchParams.set('book', next);
    window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
  }
  const scenes = useQuery({
    queryKey: ['scenes', id, effectiveBook],
    queryFn: () => api<Scene[]>(`/projects/${urlId(id)}/books/${urlId(effectiveBook)}/scenes`),
    enabled: !!effectiveBook,
  });
  if (project.isLoading)
    return (
      <div className="page">
        <Loading />
      </div>
    );
  if (project.error || !project.data)
    return (
      <div className="page">
        <ErrorBox error={project.error} />
      </div>
    );
  return (
    <div className="page">
      <Link className="back" to="/library">
        <ChevronLeft size={16} /> Библиотека
      </Link>
      <div className="page-heading">
        <div>
          <div className="crumb">Проект</div>
          <h1>{project.data.title}</h1>
          <ProjectDescription description={project.data.description} />
        </div>
      </div>
      <div className="tabs">
        <button className={tab === 'books' ? 'selected' : ''} onClick={() => setTab('books')}>
          Книги и сцены
        </button>
        <button className={tab === 'facts' ? 'selected' : ''} onClick={() => setTab('facts')}>
          Факты мира
        </button>
        <Link to={'/projects/' + urlId(id) + '/autopilot'}>Автопилот книги</Link>
        <Link to={'/projects/' + urlId(id) + '/chapters'}>Главы</Link>
        <Link to={'/projects/' + urlId(id) + '/branches'}>Ветки</Link>
        <Link to={'/projects/' + urlId(id) + '/world'}>Мир и хронология</Link>
        <Link to={'/projects/' + urlId(id) + '/documents'}>План и стиль</Link>
        <Link to={'/runs?project=' + urlId(id) + (effectiveBook ? '&book=' + urlId(effectiveBook) : '')}>Задачи ИИ</Link>
      </div>
      {tab === 'books' && effectiveBook && (
        <BookProgress key={effectiveBook} projectId={id} bookId={effectiveBook} bookPicker={<label className="board-book-select">
          <span className="sr-only">Книга на доске</span>
          <select value={effectiveBook} onChange={(e) => selectBook(e.target.value)}>
            {books.data?.map((b) => <option key={b.id} value={b.id}>{b.title}</option>)}
          </select>
        </label>} />
      )}
      {tab === 'books' ? (
        <div className="project-layout">
          <section className="panel">
            <div className="section-head">
              <div>
                <h2>Книги</h2>
                <p>Состав проекта</p>
              </div>
            </div>
            {books.isLoading ? (
              <Loading />
            ) : books.error ? (
              <ErrorBox error={books.error} />
            ) : books.data?.length ? (
              books.data.map((b) => (
                <button
                  key={b.id}
                  className={'book-row ' + (b.id === effectiveBook ? 'active' : '')}
                  onClick={() => selectBook(b.id)}
                >
                  <BookText size={18} />
                  <span>{b.title}</span>
                  <span>›</span>
                </button>
              ))
            ) : (
              <p className="muted">Книг пока нет.</p>
            )}
            <CreateNamed
              label="Добавить книгу"
              description="Название книги"
              projectId={id}
              onCreate={async (title) => {
                await api(`/projects/${urlId(id)}/books`, json({ title }));
                await client.invalidateQueries({ queryKey: ['books', id] });
              }}
            />
          </section>
          <section className="panel">
            <div className="section-head">
              <div>
                <h2>Сцены</h2>
                <p>{books.data?.find((b) => b.id === effectiveBook)?.title || 'Выберите книгу'}</p>
              </div>
            </div>
            {!effectiveBook ? (
              <Empty title="Сначала добавьте книгу" text="В ней можно будет создать первую сцену." />
            ) : scenes.isLoading ? (
              <Loading />
            ) : scenes.error ? (
              <ErrorBox error={scenes.error} />
            ) : scenes.data?.length ? (
              scenes.data.map((s) => (
                <Link className="scene-row" key={s.id} to={`/projects/${urlId(id)}/scenes/${urlId(s.id)}`}>
                  <FileText size={17} />
                  <span>
                    <strong>{s.title}</strong>
                    <small>{s.status === 'accepted' ? 'Принята' : 'Черновик'}</small>
                  </span>
                  <span>→</span>
                </Link>
              ))
            ) : (
              <Empty title="Пока нет сцен" text="Добавьте сцену и начните писать." />
            )}
            {effectiveBook && (
              <CreateNamed
                label="Добавить сцену"
                description="Название сцены"
                projectId={id}
                bookId={effectiveBook}
                onCreate={async (title) => {
                  await api(`/projects/${urlId(id)}/books/${urlId(effectiveBook)}/scenes`, json({ title }));
                  await client.invalidateQueries({ queryKey: ['scenes', id, effectiveBook] });
                }}
              />
            )}
            {effectiveBook && !!scenes.data?.length && (
              <BatchScenes key={effectiveBook} project={id} book={effectiveBook} scenes={scenes.data} />
            )}
            {effectiveBook && <Transfers projectId={id} bookId={effectiveBook} />}{' '}
            {effectiveBook && <div id="book-release"><BookReleases projectId={id} bookId={effectiveBook} /></div>}
            {effectiveBook && <HistoricalSources projectId={id} bookId={effectiveBook} />}
            <ProjectArchive projectId={id} />
          </section>
        </div>
      ) : (
        <section className="panel">
          <div className="section-head">
            <div>
              <h2>Факты мира</h2>
              <p>Сведения, которые важно сохранить для истории</p>
            </div>
          </div>
          {facts.isLoading ? (
            <Loading />
          ) : facts.error ? (
            <ErrorBox error={facts.error} />
          ) : facts.data?.length ? (
            <div className="fact-list">
              {facts.data.map((f) => (
                <div key={f.id}>
                  <strong>{f.subject}</strong>
                  <span>{f.predicate}</span>
                  <span>{f.value}</span>
                  <small>{f.status}</small>
                </div>
              ))}
            </div>
          ) : (
            <p className="muted">Вы ещё не добавили факты.</p>
          )}
          <form
            className="fact-form"
            onSubmit={async (e) => {
              e.preventDefault();
              setError('');
              try {
                await api(`/projects/${urlId(id)}/facts`, json({ subject, predicate, value }));
                setSubject('');
                setPredicate('');
                setValue('');
                await client.invalidateQueries({ queryKey: ['facts', id] });
              } catch (e) {
                setError(err(e));
              }
            }}
          >
            <label>
              Кто или что
              <input
                required
                value={subject}
                onChange={(e) => setSubject(e.target.value)}
                placeholder="Персонаж, место, предмет"
              />
            </label>
            <label>
              Свойство
              <input
                required
                value={predicate}
                onChange={(e) => setPredicate(e.target.value)}
                placeholder="Например, цвет глаз"
              />
            </label>
            <label>
              Значение
              <input
                required
                value={value}
                onChange={(e) => setValue(e.target.value)}
                placeholder="Например, серые"
              />
            </label>
            <Button>Добавить факт</Button>
            {Boolean(error) && <ErrorBox error={error} />}
          </form>
        </section>
      )}
    </div>
  );
}

export function ScenePage() {
  const { id = '', sceneId = '' } = useParams();
  return <SceneLoader key={JSON.stringify([id, sceneId])} id={id} sceneId={sceneId} />;
}
function SceneLoader({ id, sceneId }: { id: string; sceneId: string }) {
  const q = useQuery({
    queryKey: ['scene', id, sceneId],
    queryFn: () => api<Scene>(`/projects/${urlId(id)}/scenes/${urlId(sceneId)}`),
  });
  const [initial, setInitial] = useState<Scene | null>(null);
  // Capture the first fresh server response, never the pre-existing cache.
  // Once open, keep the same editor even if a background refetch fails.
  useEffect(() => {
    if (q.isFetchedAfterMount && q.data && !q.error) setInitial(old => old ?? q.data);
  }, [q.isFetchedAfterMount, q.data, q.error]);
  if (initial) return <RichScene key={initial.id} projectId={id} initial={initial} />;
  if (!q.error)
    return (
      <div className="page">
        <Loading />
      </div>
    );
  return (
    <div className="page">
      <ErrorBox error={q.error} />
    </div>
  );
}
const roleLabels: Record<string, string> = {
  author_proposal: 'Предложенная замена',
  ...specialistRoles,
  quality: 'Литературная оценка',
  regression_previous: 'Сравнение с предыдущей версией',
  regression_original: 'Сравнение с исходной версией',
  architect: 'Архитектор',
  planner: 'Планирование',
  writer: 'Написание',
  scene_local_preflight: 'Локальная проверка текста',
  extractor: 'Извлечение фактов',
  continuity_reviewer: 'Проверка канона',
  style_reviewer: 'Проверка стиля',
  snapshot_reviewer_a: 'Первая проверка исправлений',
  snapshot_reviewer_b: 'Вторая проверка исправлений',
  effect_reviewer_a: 'Первая проверка последствий',
  effect_reviewer_b: 'Вторая проверка последствий',
  intention_reviewer_a: 'Первая проверка намерения',
  intention_reviewer_b: 'Вторая проверка намерения',
  proposal_reviewer: 'Независимая проверка предложения',
  quality_verifier: 'Независимая литературная проверка',
  editor: 'Редактура',
  summarizer: 'Краткое содержание',
  series_auditor: 'Аудит серии',
  embeddings: 'Поиск по смыслу',
  final_validate: 'Итоговая проверка',
};
const jobKindLabels: Record<string, string> = {
  correction_review: 'Проверка снимка исправлений',
  effect_review: 'Проверка последствий действия',
  intention_review: 'Проверка намерения',
  write: 'Написание или редактура', review: 'Проверка канона и стиля',
  quality: 'Литературная оценка', compare: 'Сравнение правки', plan: 'Планирование',
  summarize: 'Краткое содержание', concept: 'Концепция серии', outline: 'План серии',
};
export function AISettings({ search = '' }: { search?: string }) {
  const client = useQueryClient();
  const providers = useQuery({
    queryKey: ['providers'],
    queryFn: () => api<{ items: Provider[] }>('/providers'),
    refetchInterval: 10000,
  });
  const routing = useQuery({ queryKey: ['routing'], queryFn: () => api<Routing>('/routing') });
  const searchParams = new URLSearchParams(search);
  const [tab, setTab] = useState<'connections' | 'roles'>(() =>
    searchParams.get('tab') === 'roles' ? 'roles' : 'connections',
  );
  const [provider, setProvider] = useState<Provider['provider']>(() =>
    searchParams.get('provider') === 'ollama' ? 'ollama' : 'openai',
  );
  const [gigachatScope, setGigachatScope] = useState('GIGACHAT_API_PERS');
  const [name, setName] = useState('');
  const [key, setKey] = useState('');
  const [error, setError] = useState<unknown>(null);
  const [modelsFor, setModelsFor] = useState('');
  const [notice, setNotice] = useState('');
  const models = useQuery({
    queryKey: ['models', modelsFor],
    queryFn: () => allModels(modelsFor),
    enabled: !!modelsFor,
  });
  async function action(path: string) {
    setError(null);
    setNotice('');
    try {
      await api(path, json({}));
      setNotice('Команда отправлена. Состояние обновится после выполнения.');
      await client.invalidateQueries({ queryKey: ['providers'] });
      await client.invalidateQueries({ queryKey: ['models'] });
    } catch (e) {
      setError(e);
    }
  }
  return (
    <div className="page">
      <div className="page-heading">
        <div>
          <div className="crumb">Мастерская / Настройки</div>
          <h1>Настройки ИИ</h1>
          <p>Подключения, доступные модели и назначения ролей.</p>
        </div>
      </div>
      <div className="tabs">
        <button className={tab === 'connections' ? 'selected' : ''} onClick={() => setTab('connections')}>
          Подключения и модели
        </button>
        <button className={tab === 'roles' ? 'selected' : ''} onClick={() => setTab('roles')}>
          Роли ИИ
        </button>
      </div>
      {Boolean(error) && <ErrorBox error={error} />}{' '}
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {tab === 'connections' ? (
        <div className="settings-layout">
          <section className="panel">
            <div className="section-head">
              <div>
                <h2>Подключения</h2>
                <p>Ключи хранятся на сервере и не показываются повторно.</p>
              </div>
            </div>
            {providers.isLoading ? (
              <Loading />
            ) : providers.error ? (
              <ErrorBox error={providers.error} />
            ) : providers.data?.items.length ? (
              providers.data.items.map((p) => (
                <div className="provider-row" key={p.id}>
                  <div>
                    <strong>{p.name}</strong>
                    {p.key_hint && (
                      <small aria-label="Последние четыре символа ключа">•••• {p.key_hint}</small>
                    )}
                    <p>
                      {providerOptions[p.provider].label} ·{' '}
                      {p.enabled ? p.status : 'Отключено'}
                      {p.provider === 'gigachat' && p.gigachat_scope ? ' · ' + p.gigachat_scope : ''}
                    </p>
                    {p.error && <p className="error-text">{p.error}</p>}
                  </div>
                  <div className="row-actions">
                    {!p.managed && <RotateKey id={p.id} />}
                    <Button onClick={() => setModelsFor(p.id)}>Модели</Button>
                    <Button onClick={() => void action(`/providers/${urlId(p.id)}/sync`)}>Обновить</Button>
                    {p.enabled && (
                      <Button
                        onClick={() => {
                          if (
                            window.confirm(
                              `Отключить ${p.name}? Назначения, использующие это подключение, могут перестать работать.`,
                            )
                          )
                            void action(`/providers/${urlId(p.id)}/disable`);
                        }}
                      >
                        Отключить
                      </Button>
                    )}
                  </div>
                </div>
              ))
            ) : (
              <p className="muted">Подключений пока нет. Редактор доступен без ключей.</p>
            )}
            <h3 className="form-title">Добавить подключение</h3>
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                setError(null);
                setNotice('');
                try {
                  await api('/providers', json({ provider, name: name || (provider === 'ollama' ? providerOptions.ollama.label : provider), api_key: key,
                    ...(provider === 'gigachat' ? { gigachat_scope: gigachatScope } : {}) }));
                  setKey('');
                  setName('');
                  setNotice('Подключение добавлено.');
                  await client.invalidateQueries({ queryKey: ['providers'] });
                } catch (e) {
                  setError(e);
                }
              }}
            >
              <label>
                Провайдер
                <select value={provider} onChange={(e) => {
                  setProvider(e.target.value as Provider['provider']);
                  setKey('');
                }}>
                  {Object.entries(providerOptions).map(([id, option]) => (
                    <option value={id} key={id}>{option.label}</option>
                  ))}
                </select>
              </label>
              {provider === 'gigachat' && <label>
                Область доступа GigaChat
                <select value={gigachatScope} onChange={(e) => setGigachatScope(e.target.value)}>
                  <option value="GIGACHAT_API_PERS">Для физических лиц</option>
                  <option value="GIGACHAT_API_B2B">Для юридических лиц</option>
                  <option value="GIGACHAT_API_CORP">Корпоративная</option>
                </select>
                <small>Выберите область, указанную в проекте GigaChat API. Для её изменения создайте новое подключение.</small>
              </label>}
              <label>
                Название
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Например, основной аккаунт"
                />
              </label>
              <label>
                {provider === 'gigachat' ? 'Ключ авторизации GigaChat' : 'API-ключ'}
                <input
                  type="password"
                  required
                  autoComplete="off"
                  value={key}
                  onChange={(e) => setKey(e.target.value)}
                />
              </label>
              {provider === 'gigachat' && <p className="muted">Вставьте ключ авторизации из проекта GigaChat API.</p>}
              {provider === 'deepseek' && <p className="muted">Введите API-ключ DeepSeek. Доступные модели появятся после обновления каталога.</p>}
              {provider === 'ollama' && (
                <p className="muted">Введите API-ключ для облачного аккаунта Ollama. <a href="https://ollama.com/settings/keys" target="_blank" rel="noreferrer">Ключи Ollama</a></p>
              )}
              <Button className="primary">Подключить</Button>
            </form>
          </section>
          <section className="panel">
            <h2>Каталог моделей</h2>
            <p className="muted">Выберите подключение, чтобы посмотреть сохранённый каталог.</p>
            {models.data && (
              <p className="muted">
                Состояние: {models.data.status}. Последнее успешное обновление:{' '}
                {models.data.last_success_at
                  ? new Date(models.data.last_success_at * 1000).toLocaleString('ru-RU')
                  : 'ещё не было'}
                . Моделей: {models.data.items.length}.
              </p>
            )}
            {models.data?.is_stale && (
              <p className="notice">Каталог может быть устаревшим. Обновите модели для подключения.</p>
            )}
            {models.data?.error && <p className="error">{models.data.error}</p>}
            {!modelsFor ? (
              <Empty title="Модель не выбрана" text="Откройте модели нужного подключения." />
            ) : models.isLoading ? (
              <Loading />
            ) : models.error ? (
              <ErrorBox error={models.error} />
            ) : models.data?.items.length ? (
              <div className="model-list">
                {models.data.items.map((m) => (
                  <div key={modelsFor + '/' + m.id}>
                    <strong>{m.id}</strong>
                    <small>
                      {m.state} {m.input_limit ? `· контекст ${m.input_limit.toLocaleString('ru-RU')}` : ''}
                    </small>
                    <details>
                      <summary>Проверить совместимость</summary>
                      <p className="muted">Пробный запрос обращается к провайдеру.</p>
                      {Object.entries(m.probes ?? {}).map(([name, value]) => {
                        if (typeof value === 'string') {
                          return name.startsWith('resolved/') && value
                            ? <p key={name}>Модель из последнего ответа ({name.slice('resolved/'.length)}): {value}</p>
                            : null;
                        }
                        if (!value || typeof value.result !== 'string' || typeof value.at !== 'number' || !Number.isFinite(value.at)) return null;
                        return <p key={name}>{name}: {value.result} · {new Date(value.at * 1000).toLocaleString('ru-RU')}</p>;
                      })}
                      <ModelProbe
                        model={m}
                        connectionId={modelsFor}
                        provider={providers.data?.items.find((p) => p.id === modelsFor)?.provider}
                      />
                    </details>
                  </div>
                ))}
              </div>
            ) : (
              <p className="muted">Каталог пуст. Обновите модели для подключения.</p>
            )}
          </section>
        </div>
      ) : routing.isLoading ? (
        <Loading />
      ) : routing.error ? (
        <ErrorBox error={routing.error} />
      ) : routing.data ? (
        <RoutingRoles
          initial={routing.data}
          initialProject={searchParams.get('project') ?? ''}
          providers={providers.data?.items ?? []}
          onSaved={() => void client.invalidateQueries({ queryKey: ['routing'] })}
        />
      ) : null}
    </div>
  );
}
export function RunsPage() {
  const route = useLocation();
  const navigate = useNavigate();
  const routeParams = new URLSearchParams(route.search);
  const selected = routeParams.get('run') ?? '';
  // A response from a previous view still updates the task cache, but cannot take navigation back.
  const view = useMemo(() => Symbol(), [route.key]);
  const activeView = useRef<symbol | null>(null);
  useLayoutEffect(() => {
    activeView.current = view;
    return () => { activeView.current = null; };
  }, [view]);
  const repositionUntil = useRef(0);
  const [project, setProject] = useState(() => routeParams.get('project') ?? '');
  const [scene, setScene] = useState(() => routeParams.get('scene') ?? '');
  const [book, setBook] = useState(() => routeParams.get('book') ?? '');
  function initialKind(params: URLSearchParams) {
    const requested = params.get('kind');
    return requested === 'review' || requested === 'quality' || requested === 'compare' ? requested : 'write';
  }
  const [kind, setKind] = useState<string>(() => initialKind(routeParams));
  const [runOverride, setRunOverride] = useState<Record<string, Binding> | null>(null);
  const [overridePending, setOverridePending] = useState(false);
  const [instructions, setInstructions] = useState('');
  const [localPreflight, setLocalPreflight] = useState(false);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => {
    if (selected) return;
    const params = new URLSearchParams(route.search);
    setProject(params.get('project') ?? '');
    setBook(params.get('book') ?? '');
    setScene(params.get('scene') ?? '');
    setKind(initialKind(params));
  }, [route.key, route.search, selected]);
  useEffect(() => {
    if (!selected && route.hash === '#task-start') {
      repositionUntil.current = Date.now() + 5000;
      const heading = document.getElementById('task-start');
      heading?.scrollIntoView?.({ block: 'start' });
      heading?.focus({ preventScroll: true });
    }
  }, [route.key, route.hash, selected]);
  const [busy, setBusy] = useState(false);
  const [decisionFocus, setDecisionFocus] = useState<{ run: string; id: string; mode: 'correct_assertion' | 'reject_inaccurate'; serial: number } | null>(null);
  const jobKey = useRef(crypto.randomUUID());
  const client = useQueryClient();
  const projects = useQuery({ queryKey: ['projects'], queryFn: () => api<Project[]>('/projects'), enabled: !selected });
  const books = useQuery({
    queryKey: ['books', project],
    queryFn: () => api<Book[]>(`/projects/${urlId(project)}/books`),
    enabled: !selected && !!project,
  });
  const scenes = useQuery({
    queryKey: ['scenes', project, book],
    queryFn: () => api<Scene[]>(`/projects/${urlId(project)}/books/${urlId(book)}/scenes`),
    enabled: !selected && !!project && !!book,
  });
  const jobs = useQuery({
    queryKey: ['jobs', project],
    queryFn: () => api<{ items: (Job & { book_id?: string | null })[] }>(`/jobs${project ? '?project_id=' + urlId(project) : ''}`),
    enabled: !selected,
    refetchInterval: 5000,
  });
  const details = useQuery({
    queryKey: ['job', selected],
    queryFn: () => api<Job>('/jobs/' + urlId(selected)),
    enabled: !!selected,
    refetchInterval: 5000,
  });
  useEffect(() => {
    if (selected) {
      const heading = document.getElementById('task-details');
      window.scrollTo(0, 0);
      heading?.focus({ preventScroll: true });
    }
  }, [route.key, selected]);
  const taskProject = details.data?.project_id || routeParams.get('project') || '';
  const taskSceneId = details.data?.scene_id || '';
  const taskScene = useQuery({
    queryKey: ['task-scene', taskProject, taskSceneId],
    queryFn: () => api<Scene>(`/projects/${urlId(taskProject)}/scenes/${urlId(taskSceneId)}`),
    enabled: !!selected && !!taskProject && !!taskSceneId && !details.data?.branch_id,
  });
  const taskBook = taskScene.data?.book_id || routeParams.get('book') || '';
  const batchMarked = !!details.data?.routing_snapshot && Object.hasOwn(details.data.routing_snapshot, 'batch_draft');
  const taskCampaigns = useQuery({
    queryKey: ['campaigns', taskProject],
    queryFn: () => api<{id:string; job_id:string|null; workflow_mode?:string}[]>(`/campaigns?project_id=${urlId(taskProject)}`),
    enabled: !!selected && !!taskProject && batchMarked, refetchInterval: 5000,
  });
  const campaignManaged = batchMarked && !!taskCampaigns.data?.some(c => c.job_id === selected && c.workflow_mode === 'batch_draft');
  const campaignUnknown = batchMarked && !taskCampaigns.data;
  const resumeAnchor = !campaignManaged && !campaignUnknown && details.data?.status === 'paused_user'
    && (details.data.kind === 'write' || details.data.kind === 'review') ? 'resume-stage' : undefined;
  const taskActions = details.data && !campaignManaged && !campaignUnknown ? availableJobActions(details.data.status, details.data.error, details.data.kind, details.data.routing_snapshot) : [];
  const draft = (route.state as { comparisonDraft?: { project?: string; book?: string; scene?: string; revision?: string; quote?: string; comment?: string } } | null)?.comparisonDraft;
  const comparisonDraft = kind === 'compare' && draft && draft.project === project && draft.book === book && draft.scene === scene
    && typeof draft.revision === 'string' && typeof draft.quote === 'string' && draft.quote ? draft : null;
  const comparisonStale = !!comparisonDraft && scenes.data?.find(s => s.id === scene)?.revision_id !== comparisonDraft.revision;
  function taskUrl(id: string, projectId: string, bookId?: string | null) {
    const params = new URLSearchParams();
    if (projectId) params.set('project', projectId);
    if (bookId) params.set('book', bookId);
    params.set('run', id);
    return `/runs?${params}#task-details`;
  }
  const listUrl = taskProject ? `/runs?project=${urlId(taskProject)}${taskBook ? `&book=${urlId(taskBook)}` : ''}` : '/runs';
  async function command(path: string, body: unknown) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const response = await api<Job>(path, {
        ...json(body),
        ...(path === '/jobs' ? { headers: { 'Idempotency-Key': jobKey.current } } : {}),
      });
      if (path === '/jobs') {
        jobKey.current = crypto.randomUUID();
      }
      client.setQueryData(['job', response.id], response);
      if (response.id !== selected && activeView.current === view) {
        navigate(taskUrl(response.id, response.project_id || taskProject || project, selected ? taskBook : book));
      }
      await client.invalidateQueries({ queryKey: ['jobs'] });
      await client.invalidateQueries({ queryKey: ['job', selected] });
    } catch (e) {
      if (activeView.current === view) setError(e);
    } finally {
      setBusy(false);
    }
  }
  if (selected) {
    return (
      <div className="page">
        <nav className="task-navigation" aria-label="Вернуться из задачи">
          <Link className="back" to={listUrl}><ChevronLeft size={16} aria-hidden="true" /> К списку задач</Link>
          {taskProject && taskBook && <Link className="back" to={`/projects/${urlId(taskProject)}?book=${urlId(taskBook)}#book-progress`}>К доске книги</Link>}
        </nav>
        <div className="page-heading">
          <div>
            <h1 id="task-details" tabIndex={-1}>Результат задачи{details.data?.scene_title ? `: ${details.data.scene_title}` : ''}</h1>
            {details.data && <p>{jobKindLabels[details.data.kind] || 'Задача ИИ'}</p>}
          </div>
        </div>
        {Boolean(error) && <ErrorBox error={error} />}
        <section className="panel" aria-label="Подробности задачи">
          {details.isLoading && <p role="status">Загружаем выбранную задачу…</p>}
          {details.error && (
            <div role="alert">
              <p>{details.data ? 'Не удалось обновить задачу. Показаны последние полученные данные.' : 'Не удалось открыть задачу. Проверьте ссылку и повторите загрузку.'}</p>
              <button type="button" className="button" onClick={() => void details.refetch()}>Загрузить задачу заново</button>
            </div>
          )}
          {details.data && (
            <div className="job-detail">
              <p>
                {details.data.error === 'checkpoint_protocol_conflict' ? 'Остановлена перед отправкой' : jobStatus(details.data.status)}
                {details.data.stage !== 'done' && ` · ${roleLabels[details.data.stage] || details.data.stage}`}
              </p>
              <TaskModelTrace job={details.data} />
              <TaskUsageSummary job={details.data} />
              <TaskStageGraph key={'graph:'+selected} runId={selected} continuationAnchor={resumeAnchor} />
              {details.data.status === 'unknown_remote_outcome' && <BatchWriterRecovery key={'writer:'+selected} runId={selected} />}
              {details.data.status === 'unknown_remote_outcome' && <BatchWriterRecovery key={'specialist:'+selected} runId={selected} kind="specialist" />}
              {(details.data.status === 'unknown_remote_outcome' || details.data.status === 'waiting_disclosure') && <BatchDisclosureRecovery key={'disclosure:'+selected} runId={selected} />}
              {resumeAnchor && <div id={resumeAnchor}>
                <InplaceContinuation key={'continuation:'+selected} runId={selected} kind={details.data.kind === 'review' ? 'review' : 'write'}
                  onQueued={() => { void client.invalidateQueries({queryKey: ['job', selected]}); void client.invalidateQueries({queryKey: ['jobs']}); }} />
              </div>}
              {details.data.kind === 'correction_review' && <CorrectionIssueHistory key={'issues:'+selected} jobId={selected} />}
              {(campaignManaged || campaignUnknown) && <p role="status">{campaignUnknown ? (taskCampaigns.error ? 'Не удалось проверить связь задачи с кампанией. ' : 'Проверяем связь задачи с кампанией. ') : 'Этой задачей управляет кампания. '}<Link to={`/projects/${urlId(taskProject)}/chapters#campaigns`}>Открыть управление кампанией</Link></p>}
              <TaskGuidance job={details.data} campaignManaged={campaignManaged || campaignUnknown} bookId={taskBook} currentRevisionId={taskScene.data?.revision_id} onDecision={taskScene.data ? (id, mode) => {
                setDecisionFocus(old => ({ run: selected, id, mode, serial: (old?.serial || 0) + 1 }));
                window.setTimeout(() => document.getElementById('extraction-decisions')?.scrollIntoView?.({ block: 'start' }), 0);
              } : undefined} />
              {taskActions.length > 0 && (
                <div className="row-actions task-commands" aria-label="Управление задачей">
                  {taskActions.map(action => (
                    <Button key={action} disabled={busy || !!details.error} onClick={() => void command(`/jobs/${urlId(selected)}/${action}`, {})}>
                      {action === 'retry' && details.data?.status === 'paused_review' ? 'Извлечь факты заново' :
                        ({ pause: 'Пауза', resume: 'Продолжить', cancel: 'Отменить', retry: 'Повторить' } as Record<string, string>)[action]}
                    </Button>
                  ))}
                </div>
              )}
              {details.data.status === 'waiting_retry' && (
                <p role="status">
                  Следующая попытка:{' '}
                  {details.data.next_attempt_at
                    ? new Date(details.data.next_attempt_at).toLocaleString('ru-RU')
                    : 'время уточняется'}
                  . Доступны пауза и отмена.
                </p>
              )}
              {details.data.error && details.data.error !== 'checkpoint_protocol_conflict' && <ErrorBox error={details.data.error} />}{' '}
              <JobPreview id={selected} status={details.data.status} preview={details.data.preview} />
              <RecheckExtraction key={selected} job={details.data} onQueued={id=>{
                if (activeView.current === view) navigate(taskUrl(id, taskProject, taskBook));
                void client.invalidateQueries({queryKey:['jobs']});
              }}/>
              {details.data.kind==='review'&&!details.data.branch_id&&
                ['paused_review','succeeded'].includes(details.data.status)&&
                details.data.project_id&&details.data.scene_id&&
                <WorldObservations key={'observations-'+selected} project={details.data.project_id}
                  scene={details.data.scene_id} run={selected}/>}
              {!!details.data.steps?.length && <h2 className="task-stages-title">Этапы задачи</h2>}
              {details.data.steps?.map((s, i) => (
                <section className="task-stage" key={i}>
                  <div className="task-stage-heading"><h3>{roleLabels[s.role] || s.role}</h3><span>{jobStatus(s.status)}</span></div>
                  {s.advisory && <p>Наблюдения специалиста: не являются итоговым заключением и не учитываются в оценке.</p>}
                  <StepReason step={s} source={details.data?.branch_id ? undefined : taskScene.data} />
                  {s.retry_instruction && <p>Назначена одна повторная проверка с уточнением требований к цитатам.</p>}
                  {s.role === 'proposal_reviewer' && s.output && <ProposalReport output={s.output} />}
                  {s.quality && <QualityReport report={s.quality} job={selected} step={i + 1}
                    revision={s.revision_id} provider={s.provider} model={s.actual_model || s.model}
                    created={details.data?.created_at} review={s.output}
                    authorDecisionContext={taskProject && taskBook && details.data.scene_id && !details.data.branch_id
                      && ['quality', 'write', 'compare'].includes(details.data.kind)
                      ? { project: taskProject, book: taskBook, scene: details.data.scene_id } : undefined} />}
                  {s.verification_quality && <QualityReport report={s.verification_quality} job={selected} step={i + 1}
                    revision={s.revision_id} provider={s.provider} model={s.actual_model || s.model}
                    created={details.data?.created_at} review={s.output}
                    independentMethod={{routing: details.data.routing_snapshot?.quality_verifier_method,
                      step: s.independent_review_method}} />}
                  {s.regression && <RegressionReport report={s.regression} job={selected} step={i + 1} />}
                  {details.data?.kind === 'review' && !details.data.branch_id &&
                    ['paused_review','succeeded'].includes(details.data.status) &&
                    details.data.project_id && details.data.scene_id && s.role === 'extractor' &&
                    s.status === 'succeeded' && !!s.extraction?.ids?.length && !s.extraction.rejected?.length &&
                    <div id="extraction-decisions"><ExtractionDecisions key={selected + ':' + (decisionFocus?.run === selected ? decisionFocus.serial : 0)} project={details.data.project_id}
                      scene={details.data.scene_id} run={selected} ids={s.extraction.ids} output={s.output}
                      initialFactId={decisionFocus?.run === selected ? decisionFocus.id : undefined}
                      initialMode={decisionFocus?.run === selected ? decisionFocus.mode : undefined}/></div>}
                  {s.candidate && (
                    <details><summary>Предложенный текст сцены</summary><pre>{s.candidate}</pre></details>
                  )}
                  {s.output && !s.regression && !s.quality && !s.verification_quality && (
                    <details>
                      <summary>{s.advisory ? 'Наблюдения и цитаты' : 'Технические данные этапа'}</summary>
                      <pre>{typeof s.output === 'string' ? s.output : JSON.stringify(s.output, null, 2)}</pre>
                    </details>
                  )}
                  {s.output && (s.regression || s.quality || s.verification_quality) && (
                    <details>
                      <summary>Результат этапа</summary>
                      <pre>{typeof s.output === 'string' ? s.output : JSON.stringify(s.output, null, 2)}</pre>
                    </details>
                  )}
                </section>
              ))}
            </div>
          )}
        </section>
      </div>
    );
  }
  return (
    <div className="page">
      <div className="page-heading">
        <div>
          <div className="crumb">Мастерская / Задачи</div>
          <h1>Задачи</h1>
          <p>Запуски, их этапы и результаты.</p>
          {project && <a href={'/projects/' + urlId(project) + (book ? '?book=' + urlId(book) : '') + '#book-progress'}>Открыть доску работы над книгой</a>}
        </div>
      </div>
      {Boolean(error) && <ErrorBox error={error} />}
      {project && book && <BookProgress key={project + '/' + book} projectId={project} bookId={book} onSettled={() => {
        const heading = document.getElementById('task-start');
        if (Date.now() <= repositionUntil.current && document.activeElement === heading) {
          heading?.scrollIntoView?.({ block: 'start' });
        }
        repositionUntil.current = 0;
      }} />}
      <div className="project-layout">
        <section className="panel">
          <h2 id="task-start" tabIndex={-1}>Запустить задачу</h2>
          {route.hash === '#task-start' && <p role="status">Проверьте выбранные проект, книгу и сцену. Чтобы начать проверку, нажмите «Запустить».</p>}
          {route.hash === '#task-start' && (instructions || runOverride || overridePending) && <p className="notice">В форме сохранены прежние указания или разовое назначение модели. Проверьте их перед запуском.</p>}
          <p className="muted">Работа с ИИ начинается только после запуска.</p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (comparisonStale) {
                setError(new Error('Версия сцены изменилась или ещё не загружена. Сверьте цитату и откройте актуальный отчёт.'));
                return;
              }
              const fields = new FormData(e.currentTarget);
              void command('/jobs', {
                project_id: project,
                scene_id: scene,
                kind,
                instructions,
                routing_override: runOverride,
                ...((kind === 'write' || kind === 'review') && localPreflight ? {scene_pipeline:'local-preflight-v1'} : {}),
                ...(kind === 'compare' ? {comparison: {
                  expected_revision_id: comparisonDraft?.revision || scenes.data?.find(s => s.id === scene)?.revision_id,
                  original: fields.get('original'), replacement: fields.get('replacement'),
                  goal: fields.get('goal'),
                }} : {}),
              });
            }}
          >
            <label>
              Проект
              <select
                required
                value={project}
                onChange={(e) => {
                  setProject(e.target.value);
                  setBook('');
                  setScene('');
                }}
              >
                <option value="">Выберите проект</option>
                {projects.data?.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.title}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Книга
              <select
                required
                value={book}
                onChange={(e) => {
                  setBook(e.target.value);
                  setScene('');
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
            <label>
              Сцена
              <select required value={scene} onChange={(e) => setScene(e.target.value)} disabled={!book}>
                <option value="">Выберите сцену</option>
                {scenes.data?.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.title}
                  </option>
                ))}
              </select>
            </label>
            {Boolean(books.error) && <ErrorBox error={books.error} />}{' '}
            {Boolean(scenes.error) && <ErrorBox error={scenes.error} />}
            <label>
              Действие
              <select
                value={kind}
                onChange={(e) => {
                  setKind(e.target.value);
                  setRunOverride(null);
                  setOverridePending(false);
                }}
              >
                <option value="write">Написать или отредактировать</option>
                <option value="review">Проверить канон и стиль</option>
                <option value="quality">Оценить литературное качество без правок</option>
                <option value="compare">Сравнить правку без применения</option>
                <option value="plan">Планировать</option>
                <option value="summarize">Подвести итог</option>
              </select>
            </label>
            {kind === 'write' && (
              <p className="muted">
                Для пустой сцены будет создан черновик. Если текст уже есть, сначала пройдёт
                проверка. Редактор предложит правки только по подтверждённым замечаниям.
                Результаты сравнения и независимой проверки появятся в истории запуска.
              </p>
            )}
            {(kind === 'write' || kind === 'review') && <label>
              <input type="checkbox" checked={localPreflight} onChange={(e) => setLocalPreflight(e.target.checked)} />
              Защищённый конвейер сцены
              <span className="muted">Начинает проверку с локального анализа и сохраняет результаты по этапам. Продолжение зависит от актуальности текста, настроек моделей и сохранённых результатов. Используются модели без Google.</span>
            </label>}
            {kind === 'quality' && (
              <p className="muted">
                Две разные модели оценят текущую сцену по десяти критериям. Текст сохранится без изменений.
                Баллы, цитаты и рекомендации каждой модели появятся в истории запуска.
              </p>
            )}
            {kind === 'compare' && <div key={scene}>
              <p>Критик увидит два варианта в случайном порядке. Рабочая версия останется прежней при любом результате.</p>
              {comparisonDraft && <p role="status">Цитата и комментарий перенесены из отчёта. Проверьте их и предложите замену. Отправка не изменяет текст.</p>}
              {comparisonStale && <p role="alert">Версия сцены изменилась или ещё не загружена. Сверьте цитату и откройте актуальный отчёт.</p>}
              <details><summary>Текущий текст сцены</summary>
                <p style={{whiteSpace:'pre-wrap'}}>{scenes.data?.find(s => s.id === scene)?.text}</p>
              </details>
              <label>Точная цитата<textarea name="original" required rows={3} defaultValue={comparisonDraft?.quote}/></label>
              <label>Предлагаемая замена<textarea name="replacement" rows={3} placeholder="Пустое поле означает удаление" defaultValue={comparisonDraft?.quote}/></label>
              <label>Что должна исправить правка<textarea name="goal" required minLength={3} maxLength={1500} rows={3} defaultValue={comparisonDraft?.comment?.slice(0, 1500)}/></label>
            </div>}
            {kind !== 'compare' && <label>
              Дополнительные указания
              <textarea rows={3} value={instructions} onChange={(e) => setInstructions(e.target.value)} />
            </label>}
            <p className="muted">Запуск отправляет выбранный текст и контекст назначенным моделям. Дополнительные проверки и повторы могут увеличить стоимость.</p>
            <RunOverride
              key={kind}
              kind={kind}
              onChange={(v, pending) => {
                setRunOverride(v);
                setOverridePending(pending);
              }}
            />
            <Button className="primary" type="submit" disabled={busy || overridePending || comparisonStale}>
              {busy ? 'Отправка…' : 'Запустить'}
            </Button>
          </form>
        </section>
        <section className="panel">
          <h2>История запусков</h2>
          {jobs.isLoading ? (
            <Loading />
          ) : jobs.error ? (
            <ErrorBox error={jobs.error} />
          ) : jobs.data?.items.length ? (
            jobs.data.items.map((j) => (
              <Link className="job-row" key={j.id} to={taskUrl(j.id, j.project_id || project, j.book_id)}>
                <span>
                  <strong>{jobKindLabels[j.kind] || j.kind}</strong>
                  {j.scene_title && <small>{j.scene_title}</small>}
                  <small>
                    {j.stage === 'done' ? 'Завершено' : roleLabels[j.stage] || j.stage} · {new Date(j.created_at).toLocaleString('ru-RU')}
                  </small>
                </span>
                <span>{jobStatus(j.status)} →</span>
              </Link>
            ))
          ) : (
            <Empty title="Задач пока нет" text="Запущенные операции появятся здесь." />
          )}
        </section>
      </div>
    </div>
  );
}

export default Shell;
