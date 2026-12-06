// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { api } from './api';
import { SystemStatus } from './SystemStatus';

vi.mock('./api', () => ({ api: vi.fn() }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it.each([
  { verified: true, label: 'да' },
  { verified: false, label: 'нет' },
  { verified: undefined, label: 'нет сведений' },
])('shows recorded result without claiming an earlier successful restore ($label)', async ({ verified, label }) => {
  vi.mocked(api).mockResolvedValue({
    disk_free: 2 * 1024 ** 3, disk_total: 4 * 1024 ** 3,
    backup: { local_status: 'completed', offsite_status: 'not_configured', retention_status: 'failed', metadata_status: 'failed' },
    backup_success: { timestamp: '2026-12-06T12:00:00Z', size_bytes: 2097152 },
    restore_drill: { status: 'failed', public_table_contents_verified: verified },
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><SystemStatus /></QueryClientProvider>);
  expect(await screen.findByText('Локальная копия: успешно')).toBeTruthy();
  expect(screen.getByText('Копия в Restic: не настроено')).toBeTruthy();
  expect(screen.getByText('Размер локального снимка: 2.0 МиБ')).toBeTruthy();
  expect(screen.getByRole('alert').textContent).toContain('более старому снимку');
  expect(screen.getByText(`Проверено содержимое таблиц: ${label}`)).toBeTruthy();
  expect(screen.getByText(/файловая система контейнера/i)).toBeTruthy();
  expect(screen.getByText(/дата предыдущего успешного восстановления не записываются/i)).toBeTruthy();
  client.clear();
});

it('treats missing records as unknown', async () => {
  vi.mocked(api).mockResolvedValue({ disk_free: 0, disk_total: 0, backup: {}, restore_drill: {} });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><SystemStatus /></QueryClientProvider>);
  expect(await screen.findByText('Локальная копия: нет сведений')).toBeTruthy();
  expect(screen.getByText('Проверено содержимое таблиц: нет сведений')).toBeTruthy();
  expect(screen.getByText('Размер локального снимка: нет сведений')).toBeTruthy();
  client.clear();
});
