import { criteria } from './QualityPolicy';
import { scoreExplanation } from './scoreExplanation';
import { FindingIntentAction } from './FindingIntentAction';
import type { Job, Scene } from './api';

type Evidence = {
  dimension?: string;
  stronger?: string;
  index?: number;
  A?: string;
  B?: string;
  quote_a?: string;
  quote_b?: string;
  explanation?: string;
};
type Score = {
  total?: number | null;
  scores?: Record<string, number | null>;
  not_applicable?: Record<string, string>;
};
type Pair = {
  reference_revision_id?: string;
  model?: string;
  reviewer?: string;
  candidate_label?: string;
  verdict?: {
    status?: string;
    reasons?: string[];
    reference_score?: Score;
    candidate_score?: Score;
  };
  review?: { preferred?: string; rationale?: string; dimensions?: Evidence[]; targets?: Evidence[] };
};
export type Regression = {
  status: string;
  reasons?: string[];
  baseline_revision_id?: string;
  previous_revision_id?: string;
  step_percent?: number | null;
  cumulative_percent?: number | null;
  comparisons?: Pair[];
  statistics?: object;
};
type Props = { report: Regression; job: string; step: number };

const labels: Record<string, string> = {
  FAIL: 'Обнаружено ухудшение', INCONCLUSIVE: 'Недостаточно оснований',
  HIGH: 'Существенное', CRITICAL: 'Критическое', LOW: 'Незначительное',
  MEDIUM: 'Заметное', INFO: 'Рекомендация',
  PASS: 'Проверка правки пройдена', REJECT: 'Правка отклонена',
  REVIEW: 'Нужна проверка автора', PENDING: 'Проверка не завершена',
  meaning: 'Смысл', plot_facts: 'Сюжетные факты', author_style: 'Авторский стиль',
  emotion: 'Эмоции', characters: 'Характеры', causality: 'Причины и следствия',
  literary_devices: 'Художественные приёмы', spelling: 'Орфография',
  contradictions: 'Противоречия', audience: 'Аудитория', author_intent: 'Авторский замысел',
  significant_losses: 'Существенные потери', equal: 'равноценны', tie: 'равноценны',
  uncertain: 'недостаточно данных', present: 'проблема есть', absent: 'проблемы нет',
};
function label(key?: string) {
  return key && Object.hasOwn(labels, key) ? labels[key] : key || 'нет данных';
}
function percent(n?: number | null) {
  return n == null ? 'нет данных' : n.toLocaleString('ru-RU', {maximumFractionDigits: 2}) + ' %';
}
function version(id: string | undefined, report: Regression) {
  if (!id) return 'Версия для сравнения не указана';
  if (id === report.baseline_revision_id && id === report.previous_revision_id)
    return 'Исходная версия совпадает с предыдущей';
  if (id === report.baseline_revision_id) return 'Сравнение с исходной версией';
  if (id === report.previous_revision_id) return 'Сравнение с предыдущей версией';
  return 'Сравнение с версией ' + id;
}
function evidenceTitle(item: Evidence) {
  return item.index == null ? label(item.dimension) : 'Замечание ' + (item.index + 1);
}
function evidenceLines(item: Evidence) {
  return [
    item.stronger && 'Преимущество · ' + label(item.stronger),
    ...(['A', 'B'] as const).map(k =>
      [k, item[k] && label(item[k]), k === 'A' ? item.quote_a : item.quote_b].filter(Boolean).join(' · ')),
    item.explanation,
  ].filter(Boolean).join('\n');
}
function evidence(pair: Pair) {
  return [...(pair.review?.targets ?? []), ...(pair.review?.dimensions ?? [])];
}
function summary(pair: Pair) {
  return [
    [pair.reviewer, pair.model].filter(Boolean).join(' · '),
    pair.candidate_label && 'Предложенная правка · ' + pair.candidate_label,
    pair.review && 'Выбор рецензента · ' + label(pair.review.preferred),
    pair.review?.rationale, ...(pair.verdict?.reasons ?? []),
  ].filter(Boolean).join('\n');
}
function changes(report: Regression) {
  return 'Изменено за шаг · ' + percent(report.step_percent) +
    '\nОтносительно исходника · ' + percent(report.cumulative_percent);
}
// Keep all manuscript and provider text literal even in a Markdown viewer.
function literal(text: string) {
  return text.split(/\r\n?|\n/).map(line => '    ' + line).join('\n');
}
export function exportReport(props: Props, format: 'md' | 'json') {
  const json = JSON.stringify(props, null, 2);
  if (format === 'json') return json;
  const { report } = props;
  return [
    '# Контроль качества правки',
    literal([label(report.status), changes(report), ...(report.reasons ?? [])].join('\n')),
    ...((report.comparisons ?? []).some(pair => pair.verdict?.reference_score || pair.verdict?.candidate_score) ? [scoreExplanation] : []),
    ...(report.comparisons ?? []).flatMap(pair => [
      '## Независимое сравнение',
      literal([version(pair.reference_revision_id, report), label(pair.verdict?.status), summary(pair)].join('\n')),
      ...evidence(pair).map(item => literal(evidenceTitle(item) + '\n' + evidenceLines(item))),
    ]),
    '## Полные данные', literal(json),
  ].join('\n\n');
}
function download(props: Props, format: 'md' | 'json') {
  saveFile(props, format, exportReport(props, format));
}
function saveFile(props: Pick<Props, 'job' | 'step'>, format: 'md' | 'json', content: string) {
  const type = format === 'md' ? 'text/markdown' : 'application/json';
  const a = document.createElement('a');
  const url = URL.createObjectURL(new Blob([content], { type: type + ';charset=utf-8' }));
  a.href = url;
  a.download = 'quality-' + props.job + '-' + props.step + '.' + format;
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function points(score?: Score, key?: string) {
  if (key && score?.not_applicable?.[key]) return 'Неприменимо · ' + score.not_applicable[key];
  const value = key ? score?.scores?.[key] : score?.total;
  return value?.toLocaleString('ru-RU', {maximumFractionDigits: 2}) ?? '—';
}
function Scores({ pair }: { pair: Pair }) {
  const a = pair.verdict?.reference_score, b = pair.verdict?.candidate_score;
  if (!a && !b) return null;
  return (
    <><p>{scoreExplanation}</p><table>
      <thead><tr><th>Критерий</th><th>База</th><th>Правка</th></tr></thead>
      <tbody>
        {criteria.map(([key, name]) => (
          <tr key={key}><th scope="row">{name}</th>
            <td>{points(a, key)}</td><td>{points(b, key)}</td></tr>
        ))}
      </tbody>
      <tfoot><tr><th>Итог</th><td>{points(a)}</td><td>{points(b)}</td></tr></tfoot>
    </table></>
  );
}
export function RegressionReport(props: Props) {
  const { report } = props;
  return (
    <section className="quality-report" aria-label="Контроль качества правки">
      <h4>{label(report.status)}</h4>
      {report.status === 'PASS' && <p>Независимое сравнение пройдено. Чтобы узнать, какая версия сохранена и прошла ли она обязательные проверки, сверяйте итог запуска с текущей версией сцены.</p>}
      {report.status === 'PENDING' && <p>Это промежуточный результат этапа. Итог появится в следующих этапах при успешном выполнении проверки.</p>}
      <p>{changes(report)}</p>
      {report.reasons?.map((reason, i) => <p key={i}>{reason}</p>)}
      {report.comparisons?.map((pair, i) => (
        <details key={i}>
          <summary>{version(pair.reference_revision_id, report)} · {label(pair.verdict?.status)}</summary>
          <p>{summary(pair)}</p>
          <Scores pair={pair} />
          {evidence(pair).map((item, j) => (
            <details key={j}>
              <summary>{evidenceTitle(item)}</summary>
              <p>{evidenceLines(item)}</p>
            </details>
          ))}
        </details>
      ))}
      <details><summary>Версии, статистика и полные данные</summary>
        <pre>{JSON.stringify(report, null, 2)}</pre>
      </details>
      <div className="row-actions">
        <button type="button" className="button" onClick={() => download(props, 'md')}>Скачать Markdown</button>
        <button type="button" className="button" onClick={() => download(props, 'json')}>Скачать JSON</button>
      </div>
    </section>
  );
}

export type Quality = Score & {
  level?: string;
  minimum?: number;
  thresholds?: Record<string, number>;
  blockers?: string[];
  evidence?: {criterion: string; severity: string; quote: string; explanation: string; recommendation: string}[];
};
type QualityProps = Pick<Props, 'job' | 'step'> & {
  report: Quality;
  revision?: string;
  provider?: string;
  model?: string;
  created?: string;
  review?: string | object;
  independentMethod?: { routing?: string; step?: string };
  authorDecisionContext?: { project: string; book: string; scene: string };
};
function methodDescription(method: QualityProps['independentMethod']) {
  if (!method) return null;
  if (method.routing === 'blind-source-only-v1' && method.step === 'blind-source-only-v1')
    return 'Слепая проверка: второй модели не передавались первое заключение и отчёты специалистов.';
  return 'Прежняя методика: второй проверяющий мог видеть первое заключение; слепая проверка не подтверждена. Для допуска к выпуску нужна новая проверка.';
}
function findingTitle(key: string, severity: string) {
  return (criteria.find(([k]) => k === key)?.[1] ?? key) + ' · ' + label(severity);
}

export function StepReason({ step, source }: {
  step: Pick<NonNullable<Job['steps']>[number], 'role' | 'status' | 'reason' | 'revision_id' | 'output'>;
  source?: Pick<Scene, 'revision_id' | 'text'>;
}) {
  const reason = step.reason ? <p>{step.reason}</p> : null;
  if (step.status !== 'incomplete' || !['quality', 'quality_verifier'].includes(step.role)) return reason;

  const fallback = reason ?? <p>Неполная проверка критериев или замечаний</p>;
  const output = step.output;
  const coverage = output && typeof output === 'object' && 'coverage' in output ? output.coverage : null;
  if (!Array.isArray(coverage) || coverage.length > criteria.length) return fallback;

  const rows = coverage.filter((row): row is Record<string, unknown> =>
    !!row && typeof row === 'object' && !Array.isArray(row));
  const sourceText = step.revision_id && source?.revision_id === step.revision_id && typeof source.text === 'string'
    ? source.text : '';
  const incomplete = criteria.flatMap(([key, title]) => {
    const matches = rows.filter(row => row.criterion === key);
    const row = matches[0];
    if (matches.length !== 1 || row.status !== 'INCOMPLETE' || typeof row.reason !== 'string') return [];
    const text = row.reason.trim();
    if (!text) return [];
    const quote = typeof row.quote === 'string' && row.quote.length <= 300 && row.quote.trim() ? row.quote : '';
    const offset = quote ? sourceText.indexOf(quote) : -1;
    return [{ key, title, explanation: text.length > 500 ? text.slice(0, 500) + '…' : text,
      quote: offset >= 0 && offset === sourceText.lastIndexOf(quote) ? quote : '' }];
  });
  if (!incomplete.length) return fallback;
  return <section aria-label="Что осталось проверить">
    <h4>Что осталось проверить</h4>
    <ul>{incomplete.map(item => <li key={item.key}>
      <strong>{item.title}</strong>
      <p>{item.explanation}</p>
      {item.quote && <blockquote>{item.quote}</blockquote>}
    </li>)}</ul>
  </section>;
}

export function QualityReport(props: QualityProps) {
  const {report, revision, provider, model} = props;
  const title = 'Баллы по замечаниям · ' + points(report) + ' из 100';
  const scope = 'Готовность книги к публикации и внешние заимствования здесь не проверяются.';
  const decision = report.blockers?.length ? 'Есть препятствия по литературным критериям.' :
    report.blockers ? 'Пороги оценки сцены достигнуты.' : 'Нет сведений о выполнении критериев.';
  const json = JSON.stringify(props, null, 2);
  const method = methodDescription(props.independentMethod);
  function markdown() {
    return ['# ' + title, scoreExplanation, ...(method ? [method] : []), decision, scope,
      ...criteria.map(([key, name]) => literal(name + ' · ' + points(report, key))),
      ...(report.evidence ?? []).map(f => literal([
        findingTitle(f.criterion, f.severity), f.quote, f.explanation, f.recommendation,
      ].join('\n'))), '## Полные данные', literal(json),
    ].join('\n\n');
  }
  return (
    <section className="quality-report" aria-label="Литературная оценка сцены">
      <h4>{title}</h4>
      <p>{[provider, model].filter(Boolean).join(' · ')}</p>
      {revision && <p>Версия · {revision}</p>}
      {method && <p>{method}</p>}
      <p>{scoreExplanation}</p>
      <p>{decision} {scope}</p>
      <table>
        <thead><tr><th>Критерий</th><th>Баллы</th><th>Минимум</th></tr></thead>
        <tbody>
          {criteria.map(([key, name]) => (
            <tr key={key}><th scope="row">{name}</th>
              <td>{points(report, key)}</td><td>{report.not_applicable?.[key] ? '—' : report.thresholds?.[key] ?? '—'}</td></tr>
          ))}
        </tbody>
        <tfoot><tr><th>Итог</th><td>{points(report)}</td><td>{report.minimum ?? '—'}</td></tr></tfoot>
      </table>
      {report.evidence?.map((f, i) => (
        <details key={i}>
          <summary>{findingTitle(f.criterion, f.severity)}</summary>
          <blockquote>«{f.quote}»</blockquote>
          <p>{f.explanation}</p><p>{f.recommendation}</p>
          {props.authorDecisionContext && revision && <FindingIntentAction {...props.authorDecisionContext}
            run={props.job} revision={revision} step={props.step} finding={f} />}
        </details>
      ))}
      <details><summary>Статистика и полные данные</summary><pre>{json}</pre></details>
      <div className="row-actions">
        <button type="button" className="button" onClick={() => saveFile(props, 'md', markdown())}>Скачать Markdown</button>
        <button type="button" className="button" onClick={() => saveFile(props, 'json', json)}>Скачать JSON</button>
      </div>
    </section>
  );
}
