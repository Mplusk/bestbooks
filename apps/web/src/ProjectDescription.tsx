export function ProjectDescription({ description }: { description: string | null | undefined }) {
  if (!description?.trim()) return <p>Описание проекта пока не добавлено.</p>;
  if (description.length <= 280) return <p>{description}</p>;
  return <details className="project-description">
    <summary>Описание проекта</summary>
    <p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{description}</p>
  </details>;
}
