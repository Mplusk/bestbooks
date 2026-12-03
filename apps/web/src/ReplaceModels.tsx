import { useState } from 'react';
import { api, json, type Binding, type Model } from './api';

export function ReplaceModels({
  bindings,
  cache,
  labels,
  change,
}: {
  bindings: Record<string, Binding>;
  cache: Record<string, Model[]>;
  labels: Record<string, string>;
  change: (role: string, b: Binding) => void;
}) {
  const groups = new Map<string, string[]>();
  for (const [role, b] of Object.entries(bindings)) {
    if (role === 'embeddings' || !b.model || !b.connection_id) continue;
    const key = JSON.stringify([b.connection_id, b.model, b.family || null]);
    groups.set(key, [...(groups.get(key) || []), role]);
  }
  return (
    <details>
      <summary>Заменить модель сразу в нескольких ролях</summary>
      <p>
        Выберите модель из каталога. Пробы используют короткий служебный текст и могут тарифицироваться. После
        проверки перенесите замену в форму и сохраните назначения внизу страницы. Резервные модели и поиск по
        смыслу сохранятся.
      </p>
      {[...groups].map(([key, roles]) => {
        const b = bindings[roles[0]];
        return (
          <Replacement
            key={key + JSON.stringify(roles)}
            current={b}
            models={cache[b.connection_id] || []}
            roles={roles}
            labels={labels}
            apply={(model) => {
              for (const role of roles) change(role, { ...bindings[role], model });
            }}
          />
        );
      })}
    </details>
  );
}
function Replacement({
  current,
  models,
  roles,
  labels,
  apply,
}: {
  current: Binding;
  models: Model[];
  roles: string[];
  labels: Record<string, string>;
  apply: (model: string) => void;
}) {
  const [name, setName] = useState(''),
    [busy, setBusy] = useState(false),
    [passed, setPassed] = useState(''),
    [messages, setMessages] = useState<string[]>([]);
  const choices = models.filter(
    (m) =>
      m.state === 'available' &&
      m.compatibility?.generation?.state !== 'unsupported' &&
      m.id !== current.model,
  );
  const id =
    'replace-' + encodeURIComponent(JSON.stringify([current.connection_id, current.model, current.family]));
  const valid = choices.some((m) => m.id === name);
  const ops = [
    ...new Set(
      roles.map((r) =>
        r === 'writer'
          ? 'stream'
          : ['architect', 'planner', 'summarizer'].includes(r)
            ? 'text'
            : 'structured',
      ),
    ),
  ];
  async function probe() {
    setBusy(true);
    setPassed('');
    setMessages([]);
    try {
      for (const operation of ops) {
        const r = await api<{ result: string }>(
          '/providers/' + encodeURIComponent(current.connection_id) + '/probe',
          json({ model: name, operation, family: current.family || null }),
        );
        setMessages((old) => [...old, operation + ' — ' + r.result]);
        if (r.result !== 'supported') return;
      }
      setPassed(name);
    } catch (e) {
      setMessages((old) => [...old, e instanceof Error ? e.message : 'Ошибка проверки']);
    } finally {
      setBusy(false);
    }
  }
  return (
    <fieldset>
      <legend>
        {current.model} · {current.family || 'основной API'}
      </legend>
      <p>{roles.map((r) => labels[r] || r).join(', ')}</p>
      <label>
        Новая модель вместо {current.model}
        <input
          list={id}
          value={name}
          disabled={busy}
          onChange={(e) => {
            setName(e.target.value);
            setPassed('');
            setMessages([]);
          }}
        />
      </label>
      <datalist id={id}>
        {choices.map((m) => (
          <option key={m.id} value={m.id} />
        ))}
      </datalist>
      <button type="button" className="button" disabled={!valid || busy} onClick={() => void probe()}>
        Проверить {name || 'совместимость'} ({ops.length})
      </button>
      <button
        type="button"
        className="button"
        disabled={!valid || busy || passed !== name}
        onClick={() => apply(name)}
      >
        Внести {name || 'замену'} в форму
      </button>
      <div role="status">{messages.join(' · ')}</div>
    </fieldset>
  );
}
