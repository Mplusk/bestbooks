import { useQuery } from '@tanstack/react-query';
import { api } from './api';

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
};

function conclusion(report: Report) {
  const complete = report.status === 'READY' && report.book_audit_id && !report.blockers.length &&
    report.scenes.length > 0 && report.scenes.every(s =>
      s.revision_id && Number.isFinite(s.total) && !s.blockers.length);
  return complete ? 'Литературные критерии выполнены' : 'Литературная готовность не подтверждена';
}

function save(report: Report, bookId: string, checked: number, format: 'md' | 'json') {
  const snapshot = { book_id: bookId, retrieved_at: new Date(checked).toISOString(), report };
  const json = JSON.stringify(snapshot, null, 2);
  const literal = (s: string) => s.split(/\r\n?|\n/).map(line => '    ' + line).join('\n');
  const text = format === 'json' ? json : [
    '# Литературная готовность книги', conclusion(report),
    'Сводка основной ветки. Окончательное решение о публикации принимает автор.',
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
  const query = useQuery({
    queryKey: ['book-quality', base],
    queryFn: () => api<Report>(base + '/lqe/publication'),
    enabled: false,
    retry: false,
  });
  const report = query.error || query.isFetching ? undefined : query.data;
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
      {report && (
        <>
          <p role="status"><strong>{conclusion(report)}</strong></p>
          <small>Получено {new Date(query.dataUpdatedAt).toLocaleString('ru-RU')}</small>
          {report.blockers.map((reason, i) => <p key={i}>{reason}</p>)}
          {!report.scenes.length && <p>Нет сцен для оценки.</p>}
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
          <div className="row-actions">
            <button type="button" className="button" onClick={() => save(report, bookId, query.dataUpdatedAt, 'md')}>Скачать Markdown</button>
            <button type="button" className="button" onClick={() => save(report, bookId, query.dataUpdatedAt, 'json')}>Скачать JSON</button>
          </div>
        </>
      )}
    </section>
  );
}
