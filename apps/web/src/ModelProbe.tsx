import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { api, json, type Model, type Provider } from './api';
import { invalidModelIdentity, providerOptions } from './providerOptions';
export function ModelProbe({
  model,
  connectionId,
  provider,
}: {
  model: Model;
  connectionId: string;
  provider?: Provider['provider'];
}) {
  const qc = useQueryClient();
  const [operation, setOperation] = useState('text');
  const [family, setFamily] = useState('');
  const [result, setResult] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const capability = model.compatibility?.[operation === 'embeddings' ? 'embeddings' : 'generation'];
  return (
    <div className="probe">
      <label>
        Тип проверки
        <select value={operation} onChange={(e) => setOperation(e.target.value)}>
          <option value="text">Текст</option>
          <option value="structured">Структурированный ответ</option>
          <option value="stream">Поток</option>
          {provider !== 'deepseek' && provider !== 'ollama' && <option value="embeddings">Эмбеддинги</option>}
        </select>
      </label>
      <label>
        API
        <select value={family} onChange={(e) => setFamily(e.target.value)}>
          <option value="">По умолчанию</option>
          {provider && providerOptions[provider].families.map(([id, label]) => (
            <option value={id} key={id}>{label}</option>
          ))}
        </select>
      </label>
      {provider === 'ollama' && operation === 'structured' && (
        <p className="muted">BookFactory запросит JSON и проверит его по схеме после получения.</p>
      )}
      <button
        className="button"
        disabled={busy || capability?.state === 'unsupported'}
        onClick={async () => {
          setBusy(true);
          setError('');
          try {
            const r = await api<{ result: string; qualification: string }>(
              `/providers/${encodeURIComponent(connectionId)}/probe`,
              json({ model: model.id, operation, family: family || null }),
            );
            setResult(r.result === 'invalid_model_identity'
              ? invalidModelIdentity
              : `Результат: ${r.result}. Квалификация: ${r.qualification}.`);
            await qc.invalidateQueries({ queryKey: ['models', connectionId] });
          } catch (e) {
            setError(e instanceof Error ? e.message : 'Проверка не выполнена');
          } finally {
            setBusy(false);
          }
        }}
      >
        {busy ? 'Проверка…' : 'Проверить модель'}
      </button>
      {capability?.state === 'unsupported' && <p role="status">{capability.reason}</p>}
      {capability?.state === 'unknown' && (
        <p className="muted">
          {capability.reason}. Успех проверки не означает квалификацию редакционного профиля.
        </p>
      )}
      {result && <p role="status">{result}</p>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
