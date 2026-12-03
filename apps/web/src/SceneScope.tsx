import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';

type Scope = {
  at: string | null;
  calendar_id?: string;
  reading_order: number | null;
  layer: string;
  pov_id: string | null;
  plan_id: string | null;
};
export function SceneScope({ projectId, sceneId }: { projectId: string; sceneId: string }) {
  const base = '/projects/' + encodeURIComponent(projectId),
    path = base + '/scenes/' + encodeURIComponent(sceneId) + '/scope';
  const client = useQueryClient();
  const scope = useQuery({ queryKey: ['scope', sceneId], queryFn: () => api<Scope>(path) });
  const plans = useQuery({
    queryKey: ['scene-plans', projectId],
    queryFn: () =>
      api<{ id: string; title: string; approved_at: string | null }[]>(base + '/documents?kind=plan'),
  });
  const entities = useQuery({
    queryKey: ['entities', projectId],
    queryFn: () => api<{ id: string; kind: string; name: string }[]>(base + '/entities'),
  });
  const [message, setMessage] = useState(''),
    [busy, setBusy] = useState(false);
  if (!scope.data)
    return (
      <p role="status">
        {scope.error ? 'Не удалось загрузить параметры сцены' : 'Загрузка параметров сцены…'}
      </p>
    );
  const value = scope.data;
  return (
    <details className="panel">
      <summary>План, время и точка зрения</summary>
      <form
        key={JSON.stringify(value)}
        onSubmit={async (e) => {
          e.preventDefault();
          const data = new FormData(e.currentTarget);
          setBusy(true);
          setMessage('');
          try {
            await api(
              path,
              json(
                {
                  plan_id: data.get('plan') || null,
                  pov_id: data.get('pov') || null,
                  layer: data.get('layer'),
                  calendar_id: data.get('calendar') || 'story',
                  at: data.get('at') || null,
                  reading_order: data.get('reading') === '' ? null : Number(data.get('reading')),
                },
                'PUT',
              ),
            );
            await client.invalidateQueries({ queryKey: ['scope', sceneId] });
            setMessage('Сохранено');
          } catch (e) {
            setMessage(e instanceof Error ? e.message : 'Ошибка сохранения');
          } finally {
            setBusy(false);
          }
        }}
      >
        <label>
          Утверждённый план сцены
          <select defaultValue={value.plan_id ?? ''} name="plan">
            <option value="">Не выбран</option>
            {plans.data
              ?.filter((p) => p.approved_at)
              .map((p) => (
                <option key={p.id} value={p.id}>
                  {p.title}
                </option>
              ))}
          </select>
        </label>
        <label>
          Персонаж точки зрения
          <select defaultValue={value.pov_id ?? ''} name="pov">
            <option value="">Не указан</option>
            {entities.data
              ?.filter((p) => p.kind === 'character')
              .map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
          </select>
        </label>
        <label>
          Календарь
          <input defaultValue={value.calendar_id || 'story'} name="calendar" maxLength={80} />
        </label>
        <label>
          Момент действия
          <input type="number" defaultValue={value.at ?? ''} name="at" />
        </label>
        <label>
          Порядок чтения
          <input type="number" defaultValue={value.reading_order ?? ''} name="reading" />
        </label>
        <label>
          Слой повествования
          <select defaultValue={value.layer} name="layer">
            <option value="reality">Действительность</option>
            <option value="memory">Воспоминание</option>
            <option value="dream">Сон</option>
            <option value="plan">План</option>
          </select>
        </label>
        <button className="button" disabled={busy}>
          Сохранить параметры сцены
        </button>
        <span role="status">{message}</span>
      </form>
    </details>
  );
}
