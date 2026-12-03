import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, json } from './api';

type Report = {
  id: string;
  fingerprint: string;
  created_at: string;
  updated_at: string;
  characters: number;
  status: string;
  reason?: string;
  percent?: number;
  sources?: { url: string; percent: number }[];
  decisions: { accepted: boolean; reason: string; at: string }[];
};
type State = {
  enabled: boolean;
  required: boolean;
  eligible: boolean;
  can_submit: boolean;
  fingerprint: string;
  characters: number;
  scene_count: number;
  history: Report[];
};
const labels: Record<string, string> = {
  COMPLETE: 'Получен отчёт',
  PENDING: 'Ожидается результат',
  UNKNOWN: 'Нет подтверждения отправки',
  FAILED: 'Проверка не выполнена',
};

export function TextRu({ base }: { base: string }) {
  const [open, setOpen] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  const client = useQueryClient(),
    path = base + '/lqe/text-ru',
    queryKey = ['text-ru', base];
  const q = useQuery({ queryKey, queryFn: () => api<State>(path), enabled: open, retry: false });
  const state = q.error ? undefined : q.data,
    last = state?.history[0];
  async function post(suffix: string, body: unknown) {
    setBusy(true);
    setError('');
    try {
      client.setQueryData(queryKey, await api<State>(path + suffix, json(body)));
      await client.invalidateQueries({ queryKey: ['book-quality', base] });
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось выполнить запрос.');
      await q.refetch();
    } finally {
      setBusy(false);
    }
  }
  return (
    <details onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>Поиск совпадений через Text.ru</summary>
      <p>
        Сервис сравнивает текст с доступными ему источниками. Совпадения требуют чтения. Процент не
        устанавливает авторство, не меняет оценку книги и не запускает редактуру.
      </p>
      <button
        className="button"
        type="button"
        disabled={busy || q.isFetching}
        onClick={() => q.refetch()}
      >
        Обновить сведения о книге
      </button>
      {q.error && <p role="alert">Сведения недоступны.</p>}
      {error && <p role="alert">{error}</p>}
      {state && (
        <>
          <p>
            {state.required
              ? 'Для подготовки выпуска нужны актуальная проверка и положительное решение после разбора совпадений.'
              : 'Проверка необязательна.'}
          </p>
          {!state.enabled && <p>Text.ru не подключён. Серверный ключ не задан.</p>}
          <p>
            Основная ветка · сцен {state.scene_count} · символов {state.characters} · версия{' '}
            {state.fingerprint.slice(0, 12)}
          </p>
          {!state.eligible && (
            <p>Заполните все сцены. Для одной проверки требуется от 100 до 150 000 символов.</p>
          )}
          {state.enabled && state.can_submit && (
            <form
              key={state.fingerprint + (last?.id ?? '')}
              onSubmit={(e) => {
                e.preventDefault();
                const f = new FormData(e.currentTarget);
                if (!f.has('consent')) return;
                e.currentTarget.reset();
                void post('', {
                  send_to: 'Text.ru',
                  fingerprint: state.fingerprint,
                  previous_id: last?.id ?? null,
                });
              }}
            >
              <p>
                Будет отправлен полный текст текущих сцен в порядке книги. Вызов может быть платным.
                Ссылка на отчёт не создаётся. Условия обработки и хранения определяет Text.ru.
              </p>
              <label>
                <input type="checkbox" required name="consent" /> У меня есть права на передачу. Разрешаю
                отправить эту версию в Text.ru.
              </label>
              <button className="button" disabled={busy || q.isFetching}>
                Отправить книгу в Text.ru
              </button>
            </form>
          )}
          <h4>Последние проверки · до 20 записей</h4>
          {state.history.map((r, i) => (
            <details key={r.id} open={i === 0}>
              <summary>
                {new Date(r.created_at).toLocaleString('ru-RU')} · {labels[r.status]} ·{' '}
                {r.fingerprint === state.fingerprint ? 'текущая версия' : 'другая версия'}
              </summary>
              <p>
                Обновлено {new Date(r.updated_at).toLocaleString('ru-RU')} · символов {r.characters}
              </p>
              {r.reason && <p>{r.reason}</p>}
              {r.status === 'PENDING' && (
                <button
                  className="button"
                  type="button"
                  disabled={busy || !state.enabled}
                  onClick={() => post('/' + r.id + '/poll', {})}
                >
                  Запросить результат без повторной отправки текста
                </button>
              )}
              {r.status === 'COMPLETE' && (
                <>
                  <p>Уникальность по данным Text.ru · {r.percent}%</p>
                  {r.sources?.map((s, j) => (
                    <p key={j} style={{ overflowWrap: 'anywhere' }}>
                      {s.url} · совпадение {s.percent}%
                    </p>
                  ))}
                  {r.decisions.map((d, j) => (
                    <p key={j}>
                      {new Date(d.at).toLocaleString('ru-RU')} ·{' '}
                      {d.accepted ? 'Совпадения рассмотрены и допустимы' : 'Нужен разбор'} · {d.reason}
                    </p>
                  ))}
                  {i === 0 && r.fingerprint === state.fingerprint && (
                    <form
                      key={r.decisions.length}
                      onSubmit={(e) => {
                        e.preventDefault();
                        const f = new FormData(e.currentTarget);
                        void post('/' + r.id + '/decision', {
                          fingerprint: state.fingerprint,
                          previous_count: r.decisions.length,
                          accepted: f.get('decision') === 'accept',
                          reason: f.get('reason'),
                        });
                      }}
                    >
                      <label>
                        Решение
                        <select name="decision">
                          <option value="hold">Нужен разбор</option>
                          <option value="accept">Проверил источники, совпадения допустимы</option>
                        </select>
                      </label>
                      <label>
                        Основание
                        <textarea required maxLength={2000} name="reason" />
                      </label>
                      <button className="button" disabled={busy}>
                        Сохранить решение
                      </button>
                    </form>
                  )}
                </>
              )}
            </details>
          ))}
        </>
      )}
    </details>
  );
}
