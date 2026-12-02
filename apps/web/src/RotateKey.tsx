import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';
export function RotateKey({ id }: { id: string }) {
  const qc = useQueryClient();
  const [key, setKey] = useState(''),
    [busy, setBusy] = useState(false),
    [message, setMessage] = useState('');
  return (
    <details className="rotate">
      <summary>Заменить ключ</summary>
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setMessage('');
          try {
            await api('/providers/' + encodeURIComponent(id) + '/rotate', json({ api_key: key }));
            setKey('');
            setMessage('Ключ заменён; каталог будет обновлён.');
            await qc.invalidateQueries({ queryKey: ['providers'] });
            await qc.invalidateQueries({ queryKey: ['models', id] });
          } catch (e) {
            setMessage(e instanceof Error ? e.message : 'Не удалось заменить ключ');
          } finally {
            setBusy(false);
          }
        }}
      >
        <label>
          Новый API-ключ
          <input
            type="password"
            required
            minLength={8}
            autoComplete="off"
            value={key}
            onChange={(e) => setKey(e.target.value)}
          />
        </label>
        <button className="button" disabled={busy}>
          Заменить ключ
        </button>
        {message && <p role="status">{message}</p>}
      </form>
    </details>
  );
}
