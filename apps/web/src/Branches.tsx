import { RevisionConflict } from './RevisionConflict';
import { useEffect, useRef, useState } from 'react';
import { EditorContent, useEditor } from '@tiptap/react';
import type { JSONContent } from '@tiptap/core';
import StarterKit from '@tiptap/starter-kit';
import { blockIds, fromText, plain } from './RichScene';
import { Link, useParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json, ApiError, type Book, type Scene } from './api';

type Branch = {
  id: string;
  project_id: string;
  title: string;
  is_main: boolean;
  archived: boolean;
  parent_id: string | null;
};
type BranchScene = {
  id: string;
  title: string;
  text: string;
  document: JSONContent | null;
  revision_id: string;
};
type Change = { scene_id: string; draft_revision_id: string };
export function Branches() {
  const { id = '' } = useParams();
  const base = '/projects/' + encodeURIComponent(id);
  const qc = useQueryClient();
  const [dirty, setDirty] = useState(false);
  const allowLeave = () => !dirty || window.confirm('Есть несохранённые изменения варианта. Продолжить?');
  const [branch, setBranch] = useState('');
  const [book, setBook] = useState('');
  const [scene, setScene] = useState('');
  const [title, setTitle] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const branches = useQuery({ queryKey: ['branches', id], queryFn: () => api<Branch[]>(base + '/branches') });
  const books = useQuery({ queryKey: ['books', id], queryFn: () => api<Book[]>(base + '/books') });
  const scenes = useQuery({
    queryKey: ['scenes', id, book],
    queryFn: () => api<Scene[]>(base + '/books/' + encodeURIComponent(book) + '/scenes'),
    enabled: !!book,
  });
  const selected = branches.data?.find((b) => b.id === branch);
  const changes = useQuery({
    queryKey: ['branch-changes', branch],
    queryFn: () => api<Change[]>(base + '/branches/' + encodeURIComponent(branch) + '/changes'),
    enabled: !!branch,
  });
  const revision = useQuery({
    queryKey: ['branch-scene', branch, scene],
    queryFn: () =>
      api<BranchScene>(
        base + '/branches/' + encodeURIComponent(branch) + '/scenes/' + encodeURIComponent(scene),
      ),
    enabled: !!branch && !!scene,
  });
  async function create(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError('');
    try {
      const result = await api<Branch>(base + '/branches', json({ title, parent_id: branch || null }));
      setTitle('');
      setBranch(result.id);
      await qc.invalidateQueries({ queryKey: ['branches', id] });
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось создать ветку');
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
          <div className="crumb">Проект / Ветки</div>
          <h1>Ветки рукописи</h1>
          <p>Отдельные варианты сцен от сохранённого снимка.</p>
        </div>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="project-layout">
        <section className="panel">
          <h2>Ветки</h2>
          {branches.isLoading ? (
            <p>Загрузка…</p>
          ) : branches.error ? (
            <p className="error">Не удалось загрузить ветки.</p>
          ) : (
            branches.data?.map((b) => (
              <button
                key={b.id}
                className={'book-row ' + (b.id === branch ? 'active' : '')}
                onClick={() => {
                  if (allowLeave()) {
                    setBranch(b.id);
                    setScene('');
                    setDirty(false);
                  }
                }}
              >
                {b.title} {b.is_main ? '· основная' : ''} {b.archived ? '· архив' : ''}
              </button>
            ))
          )}
          <form onSubmit={create}>
            <label>
              Новая ветка
              <input
                value={title}
                required
                onChange={(e) => setTitle(e.target.value)}
                placeholder="Название варианта"
              />
            </label>
            <p className="muted">
              Снимок будет создан из {selected ? `«${selected.title}»` : 'основной ветки'}.
            </p>
            <button className="button primary" disabled={busy}>
              Создать ветку
            </button>
          </form>
          {selected && !selected.is_main && !selected.archived && (
            <button
              className="button"
              onClick={async () => {
                if (!window.confirm('Архивировать эту ветку?')) return;
                try {
                  await api(base + '/branches/' + encodeURIComponent(branch) + '/archive', json({}));
                  await qc.invalidateQueries({ queryKey: ['branches', id] });
                } catch (e) {
                  setError(e instanceof Error ? e.message : 'Ошибка архивации');
                }
              }}
            >
              Архивировать ветку
            </button>
          )}
        </section>
        <section className="panel">
          <h2>Сцена в ветке</h2>
          {!selected ? (
            <p className="muted">Выберите ветку.</p>
          ) : (
            <>
              <label>
                Книга
                <select
                  value={book}
                  onChange={(e) => {
                    if (allowLeave()) {
                      setBook(e.target.value);
                      setScene('');
                      setDirty(false);
                    }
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
                <select
                  value={scene}
                  onChange={(e) => {
                    if (allowLeave()) {
                      setScene(e.target.value);
                      setDirty(false);
                    }
                  }}
                  disabled={!book}
                >
                  <option value="">Выберите сцену</option>
                  {scenes.data?.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.title}
                    </option>
                  ))}
                </select>
              </label>
              {revision.isLoading && scene ? (
                <p>Загрузка…</p>
              ) : revision.error ? (
                <p className="error">Эта сцена отсутствует в снимке ветки или недоступна.</p>
              ) : revision.data ? (
                <BranchEditor
                  key={revision.data.revision_id}
                  base={base}
                  branch={selected}
                  initial={revision.data}
                  onDirty={setDirty}
                  onLoad={(value) => {
                    setDirty(false);
                    qc.setQueryData(['branch-scene', branch, scene], value);
                  }}
                  onSaved={() => {
                    void qc.invalidateQueries({ queryKey: ['branch-scene', branch, scene] });
                    void qc.invalidateQueries({ queryKey: ['branch-changes', branch] });
                  }}
                />
              ) : null}
              <p className="muted">
                Изменённых сцен относительно исходного снимка: {changes.data?.length ?? '—'}. Перенос в другую
                ветку не выполняется автоматически.
              </p>
            </>
          )}
        </section>
      </div>
    </div>
  );
}
function BranchEditor({
  base,
  branch,
  initial,
  onSaved,
  onDirty,
  onLoad,
}: {
  base: string;
  branch: Branch;
  initial: BranchScene;
  onSaved: () => void;
  onDirty: (value: boolean) => void;
  onLoad: (value: BranchScene) => void;
}) {
  const first = initial.document ?? fromText(initial.text);
  const saved = useRef(JSON.stringify(first));
  const dirtyRef = useRef(false);
  const [doc, setDoc] = useState<JSONContent>(first);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const [busy, setBusy] = useState(false);
  const editor = useEditor({
    extensions: [
      StarterKit.configure({
        heading: { levels: [1, 2, 3] },
        bulletList: false,
        orderedList: false,
        listItem: false,
        blockquote: false,
        codeBlock: false,
        code: false,
        strike: false,
        link: false,
        underline: false,
      }),
      blockIds,
    ],
    content: first,
    editorProps: { attributes: { 'aria-label': 'Текст варианта', class: 'prose-editor branch-editor' } },
    onCreate: ({ editor }) => {
      if (dirtyRef.current) return;
      const normalized = editor.getJSON();
      saved.current = JSON.stringify(normalized);
      dirtyRef.current = false;
      setDoc(normalized);
      onDirty(false);
    },
    onUpdate: ({ editor, transaction }) => {
      if (!transaction.docChanged) return;
      const value = editor.getJSON();
      setDoc(value);
      dirtyRef.current = JSON.stringify(value) !== saved.current;
      onDirty(dirtyRef.current);
    },
  });
  const dirty = JSON.stringify(doc) !== saved.current;
  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      if (dirtyRef.current) {
        e.preventDefault();
        e.returnValue = '';
      }
    };
    const guard = (e: MouseEvent) => {
      if (
        dirtyRef.current &&
        (e.target as Element | null)?.closest('a') &&
        !window.confirm('Есть несохранённые изменения варианта. Продолжить?')
      ) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    window.addEventListener('beforeunload', warn);
    window.document.addEventListener('click', guard, true);
    return () => {
      window.removeEventListener('beforeunload', warn);
      window.document.removeEventListener('click', guard, true);
    };
  }, [dirty]);
  useEffect(() => {
    editor?.setEditable(!busy && !branch.archived);
  }, [editor, busy, branch.archived]);
  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError('');
        try {
          await api(
            `${base}/branches/${encodeURIComponent(branch.id)}/scenes/${encodeURIComponent(initial.id)}`,
            json({ text: plain(doc), document: doc, expected_revision_id: initial.revision_id }, 'PUT'),
          );
          saved.current = JSON.stringify(doc);
          dirtyRef.current = false;
          onDirty(false);
          onSaved();
        } catch (e) {
          setError(e instanceof Error ? e.message : 'Ошибка сохранения');
          setConflict(e instanceof ApiError && e.status === 409);
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="format-toolbar">
        <button
          type="button"
          aria-label="Полужирный"
          onClick={() => editor?.chain().focus().toggleBold().run()}
        >
          <b>Ж</b>
        </button>
        <button
          type="button"
          aria-label="Курсив"
          onClick={() => editor?.chain().focus().toggleItalic().run()}
        >
          <i>К</i>
        </button>
        <button
          type="button"
          aria-label="Заголовок"
          onClick={() => editor?.chain().focus().toggleHeading({ level: 2 }).run()}
        >
          H2
        </button>
        <button
          type="button"
          aria-label="Разделитель"
          onClick={() => editor?.chain().focus().setHorizontalRule().run()}
        >
          ―
        </button>
        <button type="button" aria-label="Отменить" onClick={() => editor?.chain().focus().undo().run()}>
          ↶
        </button>
        <button type="button" aria-label="Повторить" onClick={() => editor?.chain().focus().redo().run()}>
          ↷
        </button>
      </div>
      <EditorContent editor={editor} />
      {error && !conflict && (
        <p className="error" role="alert">
          {error}. Ваш текст сохранён в поле.
        </p>
      )}
      {conflict && (
        <RevisionConflict
          projectId={branch.project_id}
          sceneId={initial.id}
          parentBranchId={branch.id}
          mine={doc}
          onLatest={(head) => {
            dirtyRef.current = false;
            onDirty(false);
            onLoad({ ...initial, ...head });
          }}
        />
      )}
      <button className="button primary" disabled={busy || branch.archived || !dirty || conflict}>
        Сохранить версию
      </button>
    </form>
  );
}
