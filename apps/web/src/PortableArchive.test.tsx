// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { ImportArchive, ProjectArchive } from './PortableArchive';
import { api } from './api';

vi.mock('./api', () => ({ api: vi.fn() }));
afterEach(() => { cleanup(); vi.clearAllMocks(); });

it('keeps the two export choices independent and only preserves IDs on explicit restore', async () => {
  vi.mocked(api).mockResolvedValue({ id: 'p', title: 'Книга', warnings: [] });
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
    <ProjectArchive projectId="p" /><ImportArchive />
  </MemoryRouter></QueryClientProvider>);
  const link = screen.getByText(/Скачать архив проекта/);
  expect(link.getAttribute('href')).toBe('/api/v1/projects/p/archive-export');
  fireEvent.click(screen.getByLabelText(/Сохранить историю замечаний/));
  fireEvent.click(screen.getByLabelText(/Включить тексты/));
  expect(link.getAttribute('href')).toContain('?include_history_payload=true&include_evidence=true');
  fireEvent.click(screen.getByText('Импортировать архив проекта'));
  const form = screen.getByLabelText('Архив BookFactory').closest('form')!;
  fireEvent.submit(form);
  await screen.findByText(/Открыть «Книга»/);
  expect(vi.mocked(api).mock.calls[0][0]).toBe('/archives/import');
  fireEvent.change(screen.getByLabelText('Способ импорта'), { target: { value: 'restore' } });
  fireEvent.submit(form);
  await waitFor(() => expect(vi.mocked(api).mock.calls[1][0]).toBe('/archives/import?preserve_ids=true'));
});
