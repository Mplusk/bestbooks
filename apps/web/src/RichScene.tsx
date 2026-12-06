import { RevisionConflict } from './RevisionConflict';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { EditorContent, useEditor } from '@tiptap/react';
import { Extension, type JSONContent } from '@tiptap/core';
import { Plugin } from '@tiptap/pm/state';
import StarterKit from '@tiptap/starter-kit';
import { api, json, ApiError, type Scene, type Revision, type Check } from './api';
import { SceneReports } from './SceneReports';
import { SceneScope } from './SceneScope';
import { AnchorDisclosure } from './AnchorDisclosure';
import { StyleMetrics } from './StyleMetrics';
import { jobStatus } from './jobStatus';
import { RevisionSignals } from './RevisionSignals';

export const blockIds = Extension.create({
  name: 'blockIds',
  addGlobalAttributes() {
    return [
      {
        types: ['paragraph', 'heading', 'horizontalRule'],
        attributes: {
          blockId: {
            default: null,
            parseHTML: (el) => el.getAttribute('data-block-id'),
            renderHTML: (attrs) => (attrs.blockId ? { 'data-block-id': attrs.blockId } : {}),
          },
        },
      },
    ];
  },
  addProseMirrorPlugins() {
    return [
      new Plugin({
        appendTransaction(transactions, _old, state) {
          if (!transactions.some((t) => t.docChanged)) return null;
          const used = new Set<string>();
          const tr = state.tr;
          state.doc.forEach((node, pos) => {
            if (!['paragraph', 'heading', 'horizontalRule'].includes(node.type.name)) return;
            let id = node.attrs.blockId as string | null;
            if (!id || used.has(id)) {
              id = crypto.randomUUID();
              tr.setNodeMarkup(pos, undefined, { ...node.attrs, blockId: id });
            }
            used.add(id);
          });
          return tr.docChanged ? tr : null;
        },
      }),
    ];
  },
});
export function fromText(text: string): JSONContent {
  return {
    type: 'doc',
    content: text.split('\n').map((line) => ({
      type: 'paragraph',
      attrs: { blockId: crypto.randomUUID() },
      content: line ? [{ type: 'text', text: line }] : [],
    })),
  };
}
export function plain(doc: JSONContent) {
  return (doc.content ?? [])
    .map((block) =>
      (block.content ?? [])
        .map((part) => (part.type === 'hardBreak' ? '\n' : part.type === 'text' ? (part.text ?? '') : ''))
        .join(''),
    )
    .join('\n');
}
const sig = (d: JSONContent) => JSON.stringify(d);
type Protected = { id: string; quote: string; revision_id: string };
function errorText(e: unknown) {
  return e instanceof Error ? e.message : 'Действие не выполнено';
}
export function RichScene({ projectId, initial }: { projectId: string; initial: Scene }) {
  const first = initial.document ?? fromText(initial.text);
  const [scene, setScene] = useState(initial),
    [document, setDocument] = useState<JSONContent>(first),
    [saved, setSaved] = useState(sig(first)),
    [saving, setSaving] = useState(false),
    [accepting, setAccepting] = useState(false),
    [error, setError] = useState<unknown>(null),
    [conflict, setConflict] = useState(false),
    [check, setCheck] = useState<Check | null>(null),
    [history, setHistory] = useState<Revision[] | null>(null),
    [showHistory, setShowHistory] = useState(false),
    [full, setFull] = useState(false),
    [search, setSearch] = useState(''),
    [replacement, setReplacement] = useState(''),
    [message, setMessage] = useState(''),
    [, redraw] = useState(0);
  const current = useRef(first),
    lastSaved = useRef(sig(first)),
    revision = useRef(initial.revision_id),
    pending = useRef(false),
    queued = useRef(false);
  const qc = useQueryClient();
  const path = `/projects/${encodeURIComponent(projectId)}/scenes/${encodeURIComponent(initial.id)}`;
  const protectedSpans = useQuery({
    queryKey: ['protected', initial.id],
    queryFn: () => api<Protected[]>(path + '/protected'),
  });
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
    editorProps: {
      attributes: { 'aria-label': 'Текст сцены', class: 'prose-editor' },
    },
    onUpdate: ({ editor }) => {
      const doc = editor.getJSON();
      current.current = doc;
      setDocument(doc);
      setCheck(null);
    },
    onSelectionUpdate: () => redraw((x) => x + 1),
  });
  async function save() {
    if (pending.current) {
      queued.current = true;
      return;
    }
    const value = current.current,
      signature = sig(value);
    if (signature === lastSaved.current) return;
    pending.current = true;
    setSaving(true);
    setError(null);
    try {
      const result = await api<Scene>(
        path,
        json(
          {
            text: plain(value),
            document: value,
            expected_revision_id: revision.current,
          },
          'PUT',
        ),
      );
      revision.current = result.revision_id;
      lastSaved.current = signature;
      setScene(result);
      setSaved(signature);
    } catch (e) {
      setError(e);
      setConflict(e instanceof ApiError && e.status === 409);
      queued.current = false;
    } finally {
      pending.current = false;
      setSaving(false);
      if (queued.current) {
        queued.current = false;
        void save();
      }
    }
  }
  const signature = sig(document),
    dirty = signature !== saved;
  useEffect(() => {
    if (!dirty || error) return;
    const t = window.setTimeout(() => void save(), 1000);
    return () => window.clearTimeout(t);
  }, [signature, saved, error]);
  useEffect(() => {
    const t = window.setInterval(() => {
      if (sig(current.current) !== lastSaved.current && !pending.current && !error) void save();
    }, 5000);
    const warn = (e: BeforeUnloadEvent) => {
      if (sig(current.current) !== lastSaved.current) {
        e.preventDefault();
        e.returnValue = '';
      }
    };
    const keys = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
        e.preventDefault();
        void save();
      }
    };
    const guard = (e: MouseEvent) => {
      const a = (e.target as Element | null)?.closest('a');
      if (
        a &&
        sig(current.current) !== lastSaved.current &&
        !window.confirm('Есть несохранённые изменения. Покинуть редактор?')
      ) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    window.addEventListener('beforeunload', warn);
    window.addEventListener('keydown', keys);
    documentGlobal().addEventListener('click', guard, true);
    return () => {
      window.clearInterval(t);
      window.removeEventListener('beforeunload', warn);
      window.removeEventListener('keydown', keys);
      documentGlobal().removeEventListener('click', guard, true);
    };
  }, [error]);
  async function openHistory() {
    setShowHistory(!showHistory);
    if (!showHistory)
      try {
        setHistory(await api<Revision[]>(path + '/revisions'));
      } catch (e) {
        setError(e);
      }
  }
  async function restore(r: Revision) {
    if (!window.confirm('Создать новую версию из этой записи?')) return;
    try {
      const result = await api<Scene>(
        path + '/restore',
        json({ revision_id: r.id, expected_revision_id: revision.current }),
      );
      const doc = result.document ?? fromText(result.text);
      revision.current = result.revision_id;
      current.current = doc;
      lastSaved.current = sig(doc);
      setDocument(doc);
      setSaved(sig(doc));
      setScene(result);
      editor?.commands.setContent(doc, { emitUpdate: false });
      setCheck(null);
    } catch (e) {
      setError(e);
    }
  }
  const selection = editor
    ? editor.state.doc.textBetween(editor.state.selection.from, editor.state.selection.to, '\n')
    : '';
  async function protect() {
    if (!selection || dirty || saving) return;
    try {
      await api(path + '/protected', json({ revision_id: revision.current, quote: selection }));
      await qc.invalidateQueries({ queryKey: ['protected', initial.id] });
      setMessage('Фрагмент защищён.');
    } catch (e) {
      setError(e);
    }
  }
  function find() {
    if (!editor || !search) return;
    let found: { from: number; to: number } | null = null;
    const start = editor.state.selection.to;
    const scan = (after: number) => {
      editor.state.doc.descendants((node, pos) => {
        if (found || !node.isText || !node.text) return;
        const index = node.text.indexOf(search, Math.max(0, after - pos));
        if (index >= 0 && pos + index >= after)
          found = { from: pos + index, to: pos + index + search.length };
      });
    };
    scan(start);
    if (!found) scan(0);
    if (found) {
      editor.chain().focus().setTextSelection(found).run();
      setMessage('Совпадение выделено.');
    } else setMessage('Совпадение не найдено. Поиск выполняется внутри отдельных текстовых фрагментов.');
  }
  function replace() {
    if (!editor || !search) return;
    const selected = editor.state.doc.textBetween(
      editor.state.selection.from,
      editor.state.selection.to,
      '\n',
    );
    if (selected !== search) {
      find();
      return;
    }
    editor.chain().focus().insertContent(replacement).run();
    setMessage('Совпадение заменено в черновике.');
  }
  async function verify() {
    try {
      setCheck(await api<Check>(path + '/checks', json({})));
      await qc.invalidateQueries({
        queryKey: ['reports', projectId, initial.id],
      });
    } catch (e) {
      setError(e);
    }
  }
  async function accept(report: Check | null, warningsAcknowledged = false) {
    if (
      !report ||
      report.status !== 'PASS' ||
      report.revision_id !== revision.current ||
      dirty ||
      saving ||
      accepting ||
      conflict
    )
      return;
    setAccepting(true);
    setError(null);
    try {
      const branches = await api<{ is_main: boolean; canon_head_id: string | null }[]>(
        `/projects/${encodeURIComponent(projectId)}/branches`,
      );
      const main = branches.find((b) => b.is_main);
      if (!main) throw new Error('Основная ветка не найдена');
      if (
        report.revision_id !== revision.current ||
        pending.current ||
        sig(current.current) !== lastSaved.current
      )
        throw new Error('Сцена изменилась. Проверьте сохранённую версию.');
      const result = await api<Scene>(
        path + '/accept',
        json({
          expected_revision_id: report.revision_id,
          check_id: report.id,
          expected_canon_head_id: main.canon_head_id,
          ...(warningsAcknowledged ? { warnings_acknowledged: true } : {}),
        }),
      );
      if (revision.current === report.revision_id) {
        setScene(result);
        setCheck(null);
      }
      void qc.invalidateQueries({
        queryKey: ['reports', projectId, initial.id],
      });
    } catch (e) {
      setError(e);
    } finally {
      setAccepting(false);
    }
  }
  return (
    <div className={'page editor-page ' + (full ? 'editor-full' : '')}>
      <Link className="back" to={'/projects/' + encodeURIComponent(projectId)}>
        ‹ К проекту
      </Link>
      <div className="page-heading">
        <div>
          <div className="crumb">Рукопись / Сцена</div>
          <h1>{scene.title}</h1>
          <p>
            {scene.status === 'accepted' ? 'Сцена принята' : 'Черновик'} ·{' '}
            {saving ? 'Сохранение…' : dirty ? 'Есть несохранённые изменения' : 'Сохранено'}
          </p>
        </div>
        <div className="row-actions">
          <button className="button" onClick={() => setFull(!full)}>
            {full ? 'Выйти из полного экрана' : 'Полный экран'}
          </button>
          <button className="button" onClick={() => void save()} disabled={!dirty || saving}>
            Сохранить
          </button>
        </div>
      </div>
      {Boolean(error) && !conflict && (
        <div className="error" role="alert">
          {errorText(error)}{' '}
          <button
            className="button"
            onClick={() => {
              setError(null);
              void save();
            }}
          >
            Повторить сохранение
          </button>
        </div>
      )}
      {conflict && (
        <RevisionConflict
          projectId={projectId}
          sceneId={initial.id}
          mine={document}
          onLatest={(head) => {
            const doc = head.document ?? fromText(head.text);
            editor?.commands.setContent(doc, { emitUpdate: false });
            const normalized = editor?.getJSON() ?? doc;
            revision.current = head.revision_id;
            current.current = normalized;
            lastSaved.current = sig(normalized);
            setDocument(normalized);
            setSaved(sig(normalized));
            setScene((old) => ({ ...old, ...head }));
            setCheck(null);
            setError(null);
            setConflict(false);
          }}
        />
      )}
      <div className="editor-layout">
        <section className="manuscript">
          <div className="format-toolbar" aria-label="Форматирование">
            <button
              aria-label="Полужирный"
              aria-pressed={editor?.isActive('bold') ?? false}
              onClick={() => editor?.chain().focus().toggleBold().run()}
            >
              <b>Ж</b>
            </button>
            <button
              aria-label="Курсив"
              aria-pressed={editor?.isActive('italic') ?? false}
              onClick={() => editor?.chain().focus().toggleItalic().run()}
            >
              <i>К</i>
            </button>
            <select
              aria-label="Стиль абзаца"
              value={
                editor?.isActive('heading', { level: 1 })
                  ? '1'
                  : editor?.isActive('heading', { level: 2 })
                    ? '2'
                    : editor?.isActive('heading', { level: 3 })
                      ? '3'
                      : '0'
              }
              onChange={(e) => {
                const n = Number(e.target.value);
                if (n === 0) editor?.chain().focus().setParagraph().run();
                else
                  editor
                    ?.chain()
                    .focus()
                    .toggleHeading({ level: n as 1 | 2 | 3 })
                    .run();
              }}
            >
              <option value="0">Абзац</option>
              <option value="1">Заголовок 1</option>
              <option value="2">Заголовок 2</option>
              <option value="3">Заголовок 3</option>
            </select>
            <button
              aria-label="Разделитель сцены"
              onClick={() => editor?.chain().focus().setHorizontalRule().run()}
            >
              ―
            </button>
            <button aria-label="Отменить" onClick={() => editor?.chain().focus().undo().run()}>
              ↶
            </button>
            <button aria-label="Повторить" onClick={() => editor?.chain().focus().redo().run()}>
              ↷
            </button>
            <span>{plain(document).trim() ? plain(document).trim().split(/\s+/).length : 0} слов</span>
          </div>
          <details className="find-box">
            <summary>Найти и заменить</summary>
            <div className="row-actions">
              <label>
                Найти
                <input value={search} onChange={(e) => setSearch(e.target.value)} />
              </label>
              <label>
                Заменить на
                <input value={replacement} onChange={(e) => setReplacement(e.target.value)} />
              </label>
              <button className="button" onClick={find}>
                Найти
              </button>
              <button className="button" onClick={replace}>
                Заменить
              </button>
            </div>
          </details>
          <EditorContent editor={editor} />
        </section>
        <aside className="panel editor-aside">
          <h2>Работа со сценой</h2>
          <p className="muted">Проверка относится к сохранённой версии текста.</p>
          <p className="muted">Созданный ИИ черновик остаётся непринятым до завершения проверок.</p>
          <button className="button full" onClick={() => void verify()} disabled={dirty || saving}>
            Проверить сцену
          </button>
          {check && (
            <div className="check-result">
              <strong>Проверка: {jobStatus(check.status)}</strong>
              <p>Замечаний: {check.issues?.length ?? 0}</p>
              <button
                className="button"
                onClick={() => void accept(check)}
                disabled={
                  dirty ||
                  saving ||
                  accepting ||
                  conflict ||
                  check.status !== 'PASS' ||
                  check.revision_id !== scene.revision_id
                }
              >
                Принять сцену
              </button>
              {check.status !== 'PASS' && (
                <p className="muted">Принятие доступно после обязательных проверок.</p>
              )}
            </div>
          )}
          <button
            className="button full"
            onClick={() => void protect()}
            disabled={!selection || dirty || saving}
          >
            Защитить выделенный фрагмент
          </button>
          {protectedSpans.error && <p className="error">Не удалось загрузить защищённые фрагменты.</p>}
          {protectedSpans.data?.map((item) => (
            <div className="protected" key={item.id}>
              <blockquote>«{item.quote}»</blockquote>
              <button
                className="button"
                onClick={async () => {
                  if (!window.confirm('Снять защиту этого фрагмента?')) return;
                  try {
                    await api(path + '/protected/' + encodeURIComponent(item.id), { method: 'DELETE' });
                    await qc.invalidateQueries({
                      queryKey: ['protected', initial.id],
                    });
                  } catch (e) {
                    setError(e);
                  }
                }}
              >
                Снять защиту
              </button>
            </div>
          ))}
          {message && <p role="status">{message}</p>}
          <button className="button full" onClick={() => void openHistory()}>
            {showHistory ? 'Скрыть историю' : 'История версий'}
          </button>
          {showHistory &&
            (history ? (
              <div className="revisions">
                {history.map((r) => (
                  <div key={r.id}>
                    <strong>{new Date(r.created_at).toLocaleString('ru-RU')}</strong>
                    <small>{r.source}</small>
                    <button className="button" disabled={dirty || saving} onClick={() => void restore(r)}>
                      Восстановить
                    </button>
                  </div>
                ))}
              </div>
            ) : (
              <p>Загрузка…</p>
            ))}
          <RevisionSignals key={'signals-'+scene.revision_id} projectId={projectId} sceneId={initial.id} revisionId={scene.revision_id} savedText={scene.text} disabled={dirty || saving} />
          <SceneScope projectId={projectId} sceneId={initial.id} />
          {scene.accepted_revision_id === scene.revision_id && !dirty && !saving &&
            <AnchorDisclosure key={scene.revision_id} project={projectId} scene={initial.id} />}
          <StyleMetrics projectId={projectId} sceneId={initial.id} revisionId={scene.revision_id} />
          <SceneReports
            projectId={projectId}
            sceneId={initial.id}
            revisionId={scene.revision_id}
            disabled={dirty || saving || accepting || conflict}
            onAccept={scene.accepted_revision_id === scene.revision_id ? undefined : accept}
          />
          <Link className="plain-link" to={'/runs?project=' + encodeURIComponent(projectId)}>
            Задачи проекта →
          </Link>
        </aside>
      </div>
    </div>
  );
}
function documentGlobal() {
  return window.document;
}
