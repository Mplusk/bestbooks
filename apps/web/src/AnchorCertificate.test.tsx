// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AnchorCertificate } from './AnchorCertificate';
import { api } from './api';

vi.mock('./api', async original => ({ ...(await original<typeof import('./api')>()), api: vi.fn() }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });
const certificate = {id:'cert', task_id:'task', source_canon_head_id:'head', certificate_sha256:'hash', current:true};
function show(allowed: boolean, existing = null as typeof certificate | null) {
  const client = new QueryClient({defaultOptions:{queries:{retry:false}}});
  render(<QueryClientProvider client={client}><AnchorCertificate project="p" scene="s" taskId="task" allowed={allowed}
    snapshotHash="snap" sourceCanonHead="head" certificate={existing} /></QueryClientProvider>);
}
it('saves a pinned certificate only on explicit action and retries the same idempotent request', async () => {
  vi.mocked(api).mockRejectedValueOnce(new Error('Сеть недоступна')).mockResolvedValueOnce(certificate);
  show(true); expect(vi.mocked(api)).not.toHaveBeenCalled();
  expect(screen.getByText(/новых запросов к моделям не будет/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', {name:'Сохранить локальный сертификат'}));
  await screen.findByText('Сеть недоступна');
  fireEvent.click(screen.getByRole('button', {name:'Сохранить локальный сертификат'}));
  await screen.findByText(/Сертификат актуален/);
  expect(vi.mocked(api).mock.calls[0]).toEqual(vi.mocked(api).mock.calls[1]);
  const [path, init] = vi.mocked(api).mock.calls[0];
  expect(path).toBe('/projects/p/scenes/s/anchor-disclosures/task/local-certificate');
  expect(JSON.parse(String(init?.body))).toEqual({expected_snapshot_hash:'snap', expected_canon_head_id:'head'});
});
it('does not offer issue for an unavailable proof and shows an existing stale certificate honestly', () => {
  show(false, {...certificate,current:false});
  expect(screen.getByText(/Сертификат не актуален/)).toBeTruthy();
  expect(screen.queryByRole('button', {name:'Сохранить локальный сертификат'})).toBeNull();
  expect(vi.mocked(api)).not.toHaveBeenCalled();
});
