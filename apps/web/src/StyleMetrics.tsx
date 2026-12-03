import { useQuery } from '@tanstack/react-query';
import { api } from './api';
import { labels } from './StyleCards';
type Metrics = {
  words: number;
  sentences: number;
  paragraphs: number;
  median_sentence_words: number;
  dialogue_paragraphs: number;
};
type Summary = {
  profile?: { fields: Record<string, string>; locked: Record<string, string> };
  metrics: Metrics;
  matches: { quote: string; source: string; revision_id: string }[];
};
export function StyleMetrics({
  projectId,
  sceneId,
  revisionId,
}: {
  projectId: string;
  sceneId: string;
  revisionId: string;
}) {
  const q = useQuery({
    queryKey: ['style-metrics', sceneId, revisionId],
    queryFn: () =>
      api<Summary>(
        `/projects/${encodeURIComponent(projectId)}/style/scenes/${encodeURIComponent(sceneId)}`,
      ),
  });
  return (
    <details className="style-metrics">
      <summary>Показатели стиля сохранённой версии</summary>
      {q.isLoading ? (
        <p>Загрузка…</p>
      ) : q.error ? (
        <p className="error">{q.error.message || 'Не удалось получить показатели.'}</p>
      ) : (
        q.data && (
          <>
            <p>
              Слов: {q.data.metrics.words}; предложений: {q.data.metrics.sentences}; абзацев:{' '}
              {q.data.metrics.paragraphs}.
            </p>
            <p>
              Медиана слов в предложении: {q.data.metrics.median_sentence_words}; абзацев диалога:{' '}
              {q.data.metrics.dialogue_paragraphs}.
            </p>
            <p>Эти показатели описывают текст и не влияют на оценку.</p>
            {q.data.profile && (
              <details>
                <summary>Действующие правила стиля сцены</summary>
                {Object.entries(q.data.profile.fields).map(([key, value]) => (
                  <p key={key}>
                    {labels[key] ?? key} · {value}
                    {q.data?.profile?.locked[key] ? ' (закреплено)' : ''}
                  </p>
                ))}
                {!Object.keys(q.data.profile.fields).length && <p>Нет утверждённых полей паспорта.</p>}
              </details>
            )}
            {q.data.matches.length ? (
              q.data.matches.map((m, i) => (
                <blockquote key={i}>
                  «{m.quote}» — источник: {m.source}
                </blockquote>
              ))
            ) : (
              <p>Длинных совпадений с образцами не найдено.</p>
            )}
          </>
        )
      )}
    </details>
  );
}
