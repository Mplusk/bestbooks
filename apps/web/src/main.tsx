import React, { lazy, Suspense, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter, useNavigate } from 'react-router-dom';
import { QueryClientProvider, useQuery } from '@tanstack/react-query';
import { BookOpen } from 'lucide-react';
import { api, postJson, setCsrf, ApiError, type Session } from './api';
import { queryClient } from './query';
import './style.css';
const Shell = lazy(() => import('./workspace'));
const err = (error: unknown) =>
  error instanceof Error
    ? error.message
    : typeof error === 'string'
      ? error
      : 'Не удалось выполнить действие';
function Button({ children, ...props }: React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button {...props} className={`button ${props.className ?? ''}`}>
      {children}
    </button>
  );
}
function ErrorBox({ error }: { error: unknown }) {
  return (
    <div className="error" role="alert">
      {err(error)}
    </div>
  );
}
function Loading() {
  return (
    <p className="muted" role="status">
      Загрузка…
    </p>
  );
}
function Login() {
  const [email, setEmail] = useState('');
  const [sent, setSent] = useState(false);
  const [error, setError] = useState('');
  const [verifying, setVerifying] = useState(false);
  const nav = useNavigate();
  useEffect(() => {
    const token = new URLSearchParams(location.hash.slice(1)).get('token');
    if (!token) return;
    history.replaceState(null, '', location.pathname + location.search);
    setVerifying(true);
    postJson('/api/v1/auth/verify', { token })
      .then(() => queryClient.invalidateQueries({ queryKey: ['session'] }))
      .then(() => nav('/library', { replace: true }))
      .catch((e) => setError(err(e)))
      .finally(() => setVerifying(false));
  }, [nav]);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError('');
    try {
      await postJson('/api/v1/auth/request', { email });
      setSent(true);
    } catch (e) {
      setError(err(e));
    }
  }
  return (
    <main className="login">
      <section className="login-brand">
        <div className="logo-mark">
          <BookOpen size={20} />
        </div>
        <div className="login-copy">
          <div className="login-book" aria-hidden="true">
            <div className="book-symbol">
              <BookOpen size={30} />
            </div>
            <span>
              BOOK
              <br />
              FACTORY
            </span>
            <small>МАСТЕРСКАЯ АВТОРА</small>
          </div>
        </div>
        <p className="login-foot">Рабочее пространство автора</p>
      </section>
      <section className="login-main">
        <div className="login-form">
          <BookOpen className="mobile-mark" />
          <h1>Вход в мастерскую</h1>
          <p className="muted">Введите адрес электронной почты, чтобы получить ссылку для входа.</p>
          {verifying ? (
            <Loading />
          ) : sent ? (
            <div className="notice" role="status">
              <strong>Проверьте почту</strong>
              <p>
                Если для этого адреса разрешён вход, мы отправили ссылку. Она действует ограниченное время.
              </p>
              <Button onClick={() => setSent(false)}>Указать другой адрес</Button>
            </div>
          ) : (
            <form onSubmit={submit}>
              <label htmlFor="email">Электронная почта</label>
              <input
                id="email"
                type="email"
                required
                autoComplete="email"
                placeholder="you@example.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
              {error && <ErrorBox error={error} />}
              <Button className="primary full" type="submit">
                Получить ссылку для входа <span>→</span>
              </Button>
            </form>
          )}
          <p className="login-note">Доступ к мастерской есть только у владельца.</p>
        </div>
      </section>
    </main>
  );
}
function App() {
  const session = useQuery({
    queryKey: ['session'],
    queryFn: async () => {
      const s = await api<Session>('/auth/me');
      setCsrf(s.csrf_token);
      return s;
    },
    retry: false,
  });
  if (session.isLoading)
    return (
      <div className="center">
        <Loading />
      </div>
    );
  if (!session.data) {
    if (session.error instanceof ApiError && session.error.status !== 401 && session.error.status !== 403)
      return (
        <div className="center">
          <div>
            <h1>Не удалось подключиться</h1>
            <ErrorBox error={session.error} />
            <Button onClick={() => void session.refetch()}>Повторить</Button>
          </div>
        </div>
      );
    return <Login />;
  }
  return (
    <Suspense
      fallback={
        <div className="center">
          <Loading />
        </div>
      }
    >
      <Shell session={session.data} />
    </Suspense>
  );
}
createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </React.StrictMode>,
);
