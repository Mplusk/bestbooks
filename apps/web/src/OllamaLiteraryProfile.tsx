import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api, json, type Provider } from './api';
import { invalidModelIdentity } from './providerOptions';

const profilePath = '/routing/ollama-literary';
const probeErrors: Record<string, string> = {
  invalid_structured_output: 'ответ не прошёл проверку формата',
  invalid_model_identity: invalidModelIdentity,
};
const profileRoles = [
  ['Мир, сюжет, персонажи и написание глав', 'GLM-5.3'],
  ['Литературное редактирование', 'Kimi K3.1 Pro'],
  ['Сюжетные противоречия и независимое сравнение правок', 'DeepSeek V4 Pro'],
  ['Стиль и повторы', 'GLM-5.3'],
  ['Память книги и предложения для энциклопедии', 'GLM-5.3 Flash'],
  ['Финальный аудит книги', 'Kimi K3.1 Pro'],
];

type ModelCheck = { model: string; available: boolean; operations: string[]; ready: string[] };
type ProfileCheck = { models: ModelCheck[]; independent: boolean; active: boolean };

export function OllamaLiteraryProfile({ project, providers, onSaved }: {
  project: string;
  providers: Provider[];
  onSaved: () => void;
}) {
  const connections = providers.filter(p => p.provider === 'ollama' && p.enabled);
  const [selected, setSelected] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const connection = connections.find(p => p.id === selected) ?? connections[0];
  const queryKey = ['ollama-literary-profile', project, connection?.id];
  const query = useQuery({
    queryKey,
    queryFn: () => api<ProfileCheck>(`${profilePath}?${new URLSearchParams({
      project_id: project, connection_id: connection.id,
    })}`),
    enabled: Boolean(connection),
    refetchInterval: query => query.state.data?.models.some(model => !model.available) ? 3000 : false,
  });

  async function activate() {
    setBusy(true);
    setError('');
    try {
      const current = (await query.refetch({ throwOnError: true })).data;
      if (!current || current.models.some(model => !model.available)) {
        throw new Error('Дождитесь обновления каталога Ollama Cloud.');
      }
      for (const model of current.models) {
        for (const operation of model.operations.filter(op => !model.ready.includes(op))) {
          setNotice(`Проверяется ${model.model}`);
          const result = await api<{ result: string }>(`/providers/${encodeURIComponent(connection.id)}/probe`,
            json({ model: model.model, family: 'chatCompletions', operation }));
          if (result.result !== 'supported') {
            throw new Error(`${model.model} · ${probeErrors[result.result] || result.result}`);
          }
        }
      }
      await api(profilePath, json({ project_id: project, connection_id: connection.id }));
      setNotice('Профиль применён к серии и её книгам.');
      onSaved();
    } catch (e) {
      setNotice('');
      setError(e instanceof Error ? e.message : 'Не удалось включить профиль Ollama Cloud.');
    } finally {
      await query.refetch();
      setBusy(false);
    }
  }

  return (
    <section className="panel" aria-label="Литературный профиль Ollama Cloud">
      <h2>Литературный профиль Ollama Cloud</h2>
      <dl>
        {profileRoles.map(([process, model]) => <div key={process}><dt>{process}</dt><dd>{model}</dd></div>)}
      </dl>
      {connection ? <>
        {connections.length > 1 && <label>Подключение Ollama Cloud
          <select value={connection.id} disabled={busy} onChange={event => {
            setSelected(event.target.value);
            setError('');
            setNotice('');
          }}>
            {connections.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>}
        {query.data?.active && <p>Профиль активен для серии.</p>}
        {query.data?.models.some(model => !model.available) && <p>Ожидаются модели из каталога Ollama Cloud.</p>}
        <p>Короткие пробы используют служебный текст и могут тарифицироваться. Смена профиля применяется к новым заданиям и требует обновления прежних проверок.</p>
        <button type="button" className="button primary" disabled={busy || !query.data ||
          query.data.models.some(model => !model.available)} onClick={() => void activate()}>
          Проверить модели и настроить серию
        </button>
        {notice && <p role="status">{notice}</p>}
        {(error || query.error) && <p role="alert">{error || query.error?.message}</p>}
      </> : <p>Добавьте ключ Ollama Cloud на вкладке «Подключения и модели», затем включите профиль здесь.</p>}
    </section>
  );
}
