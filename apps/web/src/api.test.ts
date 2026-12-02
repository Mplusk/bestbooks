// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, ApiError, json, setCsrf } from './api';

describe('API client', () => {
  afterEach(() => { vi.unstubAllGlobals(); setCsrf(''); });
  it('sends the session CSRF token on mutations but not reads', async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetcher);
    setCsrf('session-csrf');
    await api('/projects', json({ title: 'История' }));
    const options = fetcher.mock.calls[0][1] as RequestInit;
    expect(new Headers(options.headers).get('X-CSRF-Token')).toBe('session-csrf');
    expect(options.credentials).toBe('same-origin');
    await api('/projects');
    expect(new Headers((fetcher.mock.calls[1][1] as RequestInit).headers).has('X-CSRF-Token')).toBe(false);
  });
  it('reports server errors while preserving their status', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: 'Версия изменилась' }), { status: 409 })));
    await expect(api('/scene')).rejects.toMatchObject({ status: 409, message: 'Версия изменилась' } satisfies Partial<ApiError>);
  });
});
