import { jobStatus } from './jobStatus';

type Criterion = { status?: string; reason?: string };
type Report = { canon?: Criterion; source_fidelity?: Criterion; completeness?: Criterion;
  findings?: { severity?: string; description?: string; quote?: string }[] };

export function ProposalReport({ output }: { output: string | object }) {
  let report: Report;
  try { report = (typeof output === 'string' ? JSON.parse(output) : output) as Report; }
  catch { return null; }
  if (!report || typeof report !== 'object') return null;
  const rows = [ ['Соответствие канону', report.canon], ['Соответствие источникам', report.source_fidelity],
    ['Полнота предложения', report.completeness] ] as const;
  return <section className="quality-report" aria-label="Проверка предложения">
    <h4>Независимая проверка предложения</h4>
    {rows.map(([label, row]) => row && <p key={label}><strong>{label}: {jobStatus(row.status || '')}</strong>{row.reason && ` · ${row.reason}`}</p>)}
    {Array.isArray(report.findings) && report.findings.map((item, index) => <div className="finding" key={index}>
      {item.description && <p>{item.description}</p>}{item.quote && <blockquote>«{item.quote}»</blockquote>}
    </div>)}
    <p>Проверка относится к исходному контексту задачи. При изменении данных предложение может потребовать новой проверки.</p>
  </section>;
}
