// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { ImportArchive, ProjectArchive } from './PortableArchive';
import { api } from './api';

vi.mock('./api', () => ({ api: vi.fn() }));
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function prepareDownload(responses: unknown[]) {
  const fetchArchive = vi.fn();
  for (const response of responses) fetchArchive.mockResolvedValueOnce(response);
  vi.stubGlobal('fetch', fetchArchive);
  Object.defineProperty(URL, 'createObjectURL', { configurable: true, writable: true, value: vi.fn(() => 'blob:archive') });
  Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, writable: true, value: vi.fn() });
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  return { fetchArchive, click };
}
const zip = () => ({ ok: true, headers: new Headers({ 'content-type': 'application/zip' }), blob: async () => new Blob(['zip']) });

it('keeps the two export choices independent and only preserves IDs on explicit restore', async () => {
  const { fetchArchive, click } = prepareDownload([zip(), zip()]);
  vi.mocked(api).mockResolvedValue({ id: 'p', title: 'Книга', warnings: [] });
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
    <ProjectArchive projectId="p" /><ImportArchive />
  </MemoryRouter></QueryClientProvider>);
  fireEvent.click(screen.getByRole('button', { name: /Скачать архив проекта/ }));
  await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
  expect(fetchArchive.mock.calls[0][0]).toBe('/api/v1/projects/p/archive-export');
  fireEvent.click(screen.getByLabelText(/Сохранить историю замечаний/));
  fireEvent.click(screen.getByLabelText(/Включить тексты/));
  fireEvent.click(screen.getByRole('button', { name: /Скачать архив проекта/ }));
  await waitFor(() => expect(click).toHaveBeenCalledTimes(2));
  expect(fetchArchive.mock.calls[1][0]).toBe('/api/v1/projects/p/archive-export?include_history_payload=true&include_evidence=true');
  fireEvent.click(screen.getByText('Импортировать архив проекта'));
  const form = screen.getByLabelText('Архив BookFactory').closest('form')!;
  fireEvent.submit(form);
  await screen.findByText(/Открыть «Книга»/);
  expect(vi.mocked(api).mock.calls[0][0]).toBe('/archives/import');
  fireEvent.change(screen.getByLabelText('Способ импорта'), { target: { value: 'restore' } });
  fireEvent.submit(form);
  await waitFor(() => expect(vi.mocked(api).mock.calls[1][0]).toBe('/archives/import?preserve_ids=true'));
});

it('explains a missing evidence archive in place, then downloads only after the user enables it', async () => {
  const conflict = { ok: false, status: 409, json: async () => ({ detail: 'Для переноса разбора замечаний нужен архив с доказательствами' }) };
  const { fetchArchive, click } = prepareDownload([conflict, zip()]);
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><ProjectArchive projectId="p" /></MemoryRouter></QueryClientProvider>);
  fireEvent.click(screen.getByRole('button', { name: /Скачать архив проекта/ }));
  await screen.findByRole('alert');
  expect(screen.getByRole('alert').textContent).toContain('Включите «Сохранить историю замечаний');
  expect(click).not.toHaveBeenCalled();
  fireEvent.click(screen.getByLabelText(/Сохранить историю замечаний/));
  fireEvent.click(screen.getByRole('button', { name: /Скачать архив проекта/ }));
  await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
  expect(fetchArchive.mock.calls[1][0]).toContain('include_evidence=true');
  expect(screen.queryByRole('alert')).toBeNull();
});

it('does not claim the evidence checkbox fixes an unrelated conflict or expose server detail', async () => {
  prepareDownload([{ ok: false, status: 409, json: async () => ({ detail: 'Секретные данные или другая ошибка' }) }]);
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><ProjectArchive projectId="p" /></MemoryRouter></QueryClientProvider>);
  fireEvent.click(screen.getByRole('button', { name: /Скачать архив проекта/ }));
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain('требует дополнительной проверки');
  expect(alert.textContent).not.toContain('Секретные данные');
  expect(alert.textContent).not.toContain('Включите');
});

it('does not ask to enable evidence again when it was already enabled', async () => {
  prepareDownload([{ ok: false, status: 409, json: async () => ({ detail: 'Для переноса разбора замечаний нужен архив с доказательствами' }) }]);
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><ProjectArchive projectId="p" /></MemoryRouter></QueryClientProvider>);
  fireEvent.click(screen.getByLabelText(/Сохранить историю замечаний/));
  fireEvent.click(screen.getByRole('button', { name: /Скачать архив проекта/ }));
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain('требует дополнительной проверки');
  expect(alert.textContent).not.toContain('Включите');
});
