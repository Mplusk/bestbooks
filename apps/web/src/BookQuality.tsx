import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';
import { scoreExplanation } from './scoreExplanation';

type Scene = {
  scene_id: string;
  title: string;
  revision_id: string | null;
  total: number | null;
  blockers: string[];
};
type Report = {
  status: string;
  blockers: string[];
  scenes: Scene[];
  limitations: string[];
  book_audit_id: string | null;
  series_audit_id: string | null;
  fingerprint?: string | null;
};

function complete(report: Report) {
  return report.status === 'READY' && report.book_audit_id && report.series_audit_id && !report.blockers.length &&
    report.scenes.length > 0 && report.scenes.every(s =>
      s.revision_id && Number.isFinite(s.total) && !s.blockers.length);
}

function conclusion(report: Report) {
  return complete(report) ? 'Литературные критерии выполнены' : 'Литературная готовность не подтверждена';
}

function save(report: Report, bookId: string, checked: number, format: 'md' | 'json') {
  const snapshot = { book_id: bookId, retrieved_at: new Date(checked).toISOString(), report };
  const json = JSON.stringify(snapshot, null, 2);
  const literal = (s: string) => s.split(/\r\n?|\n/).map(line => '    ' + line).join('\n');
  const text = format === 'json' ? json : [
    '# Литературная готовность книги', conclusion(report),
    'Сводка основной ветки. Окончательное решение о публикации принимает автор.',
    scoreExplanation,
    ...report.blockers.map(literal), ...report.scenes.map(scene =>
      literal([scene.title, scene.total ?? 'Нет оценки', ...scene.blockers].join('\n'))),
    ...report.limitations.map(literal), '## Полные данные', literal(json),
  ].join('\n\n');
  const type = format === 'json' ? 'application/json' : 'text/markdown';
  const url = URL.createObjectURL(new Blob([text], {type: type + ';charset=utf-8'}));
  const a = document.createElement('a');
  a.href = url;
  a.download = 'book-quality-' + bookId + '.' + format;
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function BookQuality({ base, bookId }: { base: string; bookId: string }) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const query = useQuery({
    queryKey: ['book-quality', base],
    queryFn: () => api<Report>(base + '/lqe/publication'),
    enabled: false,
    retry: false,
  });
  const report = query.error || query.isFetching ? undefined : query.data;
  async function prepare(fingerprint: string) {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const proof = await api<{release_id: string}>(base + '/lqe/publication/prepare', json({fingerprint}));
      setMessage('Подготовлен выпуск ' + proof.release_id.slice(0, 8) + '. Файлы доступны в разделе выпусков книги. Книга остаётся закрытой.');
      await qc.invalidateQueries({queryKey:['book-releases', bookId]});
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Подготовка не выполнена');
      await query.refetch();
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="quality-report" aria-label="Литературная готовность книги">
      <h3>Литературная готовность книги</h3>
      <p>
        Сводка основной ветки по имеющимся проверкам. После изменения текста, настроек
        или завершения аудита обновите сводку. Решение о публикации принимает автор.
      </p>
      <button type="button" className="button" disabled={query.isFetching} onClick={() => void query.refetch()}>
        {query.isFetching ? 'Собираем сводку…' : report ? 'Обновить сводку' : 'Показать сводку'}
      </button>
      {query.error && <p role="alert" className="error">Сводка недоступна. Готовность не подтверждена.</p>}
      {error && <p role="alert" className="error">{error}</p>}
      {message && <p role="status">{message}</p>}
      {report && (
        <>
          <p role="status"><strong>{conclusion(report)}</strong></p>
          <small>Получено {new Date(query.dataUpdatedAt).toLocaleString('ru-RU')}</small>
          {report.blockers.map((reason, i) => <p key={i}>{reason}</p>)}
          {!report.scenes.length && <p>Нет сцен для оценки.</p>}
          {report.scenes.some(scene => scene.total != null) && <p>{scoreExplanation}</p>}
          {report.scenes.map(scene => (
            <details key={scene.scene_id} open={scene.blockers.length > 0}>
              <summary>
                {scene.title} · {scene.total == null ? 'нет оценки' :
                  scene.total.toLocaleString('ru-RU', {maximumFractionDigits: 2}) + ' из 100'}
                {scene.blockers.length > 0 && ' · нужна проверка'}
              </summary>
              <p>Версия · {scene.revision_id || 'нет данных'}</p>
              {scene.blockers.map((reason, i) => <p key={i}>{reason}</p>)}
            </details>
          ))}
          <p>Аудит книги · {report.book_audit_id || 'не указан'}</p>
          <p>Аудит серии · {report.series_audit_id || 'не указан'}</p>
          {report.limitations.map((note, i) => <p key={i}>{note}</p>)}
          <p>Подготовка повторно сверит все проверки и сохранит выпуск с заключением LQE. Книга останется доступна только в проекте.</p>
          <button type="button" className="button"
            disabled={busy || !report.fingerprint || !complete(report)}
            onClick={() => report.fingerprint && void prepare(report.fingerprint)}>
            {busy ? 'Проверяем книгу…' : 'Подготовить выпуск к публикации'}
          </button>
          <div className="row-actions">
            <button type="button" className="button" onClick={() => save(report, bookId, query.dataUpdatedAt, 'md')}>Скачать Markdown</button>
            <button type="button" className="button" onClick={() => save(report, bookId, query.dataUpdatedAt, 'json')}>Скачать JSON</button>
          </div>
        </>
      )}
    </section>
  );
}
