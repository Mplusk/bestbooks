import { useState } from 'react';
import { Link } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import type { JSONContent } from '@tiptap/core';
import { api, json } from './api';
const plain = (doc: JSONContent) =>
  (doc.content ?? [])
    .map((block) =>
      (block.content ?? [])
        .map((part) => (part.type === 'hardBreak' ? '\n' : part.type === 'text' ? (part.text ?? '') : ''))
        .join(''),
    )
    .join('\n');

type Head = { id: string; text: string; revision_id: string; document: JSONContent | null };
type Row = { kind: 'same' | 'mine' | 'latest'; text: string };
function diff(mine: string, latest: string): Row[] {
  const a = mine.split('\n'),
    b = latest.split('\n');
  if (a.length * b.length > 160000)
    return [
      { kind: 'mine', text: mine },
      { kind: 'latest', text: latest },
    ];
  const table = Array.from({ length: a.length + 1 }, () => new Uint32Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--)
    for (let j = b.length - 1; j >= 0; j--)
      table[i][j] = a[i] === b[j] ? 1 + table[i + 1][j + 1] : Math.max(table[i + 1][j], table[i][j + 1]);
  const out: Row[] = [];
  let i = 0,
    j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      out.push({ kind: 'same', text: a[i] });
      i++;
      j++;
    } else if (j < b.length && (i === a.length || table[i][j + 1] > table[i + 1][j]))
      out.push({ kind: 'latest', text: b[j++] });
    else out.push({ kind: 'mine', text: a[i++] });
  }
  return out;
}
export function RevisionConflict({
  projectId,
  sceneId,
  parentBranchId,
  mine,
  onLatest,
}: {
  projectId: string;
  sceneId: string;
  parentBranchId?: string;
  mine: JSONContent;
  onLatest: (head: Head) => void;
}) {
  const base = `/projects/${encodeURIComponent(projectId)}`,
    scenePath = parentBranchId
      ? `${base}/branches/${encodeURIComponent(parentBranchId)}/scenes/${encodeURIComponent(sceneId)}`
      : `${base}/scenes/${encodeURIComponent(sceneId)}`;
  const latest = useQuery({
    queryKey: ['conflict-head', projectId, sceneId, parentBranchId],
    queryFn: () => api<Head>(scenePath),
    refetchOnMount: 'always',
  });
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [branch, setBranch] = useState('');
  async function saveVariant() {
    setBusy(true);
    setError('');
    try {
      const created = await api<{ id: string }>(
        base + '/branches',
        json({
          title: 'Конфликт · ' + new Date().toLocaleString('ru-RU'),
          parent_id: parentBranchId || null,
        }),
      );
      const path = `${base}/branches/${encodeURIComponent(created.id)}/scenes/${encodeURIComponent(sceneId)}`;
      const head = await api<Head>(path);
      await api(
        path,
        json({ text: plain(mine), document: mine, expected_revision_id: head.revision_id }, 'PUT'),
      );
      setBranch(created.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось сохранить вариант');
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="conflict" aria-labelledby="conflict-title">
      <h2 id="conflict-title">Конфликт версий</h2>
      <p>
        Ваш текст остался в редакторе. Сравните его с последней сохранённой версией. Знак «−» обозначает вашу
        строку, «+» — последнюю версию. Различия форматирования в этом сравнении не показаны.
      </p>
      {latest.error ? (
        <p className="error" role="alert">
          Не удалось загрузить последнюю версию. Ваш текст остаётся в редакторе.
        </p>
      ) : latest.isFetching ? (
        <p>Загрузка сравнения…</p>
      ) : (
        latest.data && (
          <>
            <pre className="conflict-diff" aria-label="Различия версий">
              {diff(plain(mine), latest.data.text).map((row, i) => (
                <span className={'diff-' + row.kind} key={i}>
                  {row.kind === 'mine' ? '− ' : row.kind === 'latest' ? '+ ' : '  '}
                  {row.text || ' '}
                  {'\n'}
                </span>
              ))}
            </pre>
            <div className="row-actions">
              <button type="button" className="button" disabled={busy} onClick={() => void saveVariant()}>
                Сохранить мой текст в отдельной ветке
              </button>
              <button
                type="button"
                className="button"
                disabled={busy}
                onClick={() => {
                  if (window.confirm('Заменить текст в этом окне последней сохранённой версией?'))
                    onLatest(latest.data!);
                }}
              >
                Загрузить последнюю версию
              </button>
            </div>
          </>
        )
      )}
      {error && (
        <p className="error" role="alert">
          {error}. Ваш текст остаётся в редакторе.
        </p>
      )}
      {branch && (
        <p role="status">
          Ваша версия сохранена в отдельной ветке.{' '}
          <Link className="plain-link" to={base + '/branches'}>
            Открыть ветки →
          </Link>
        </p>
      )}
    </section>
  );
}
