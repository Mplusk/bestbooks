// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { Originality } from './Originality';
vi.mock('./ExternalOrigin', () => ({ ExternalOrigin: () => null }));
vi.mock('./TextRu', () => ({ TextRu: () => null }));
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
it('distinguishes an older report from a checked manuscript and displays exact advisory text', async () => {
  const quote = 'Ассистент, прочти письмо.';
  const scene = {
    title: 'Письмо',
    words: 3,
    revision_id: 'revision',
    origin: { markers: {}, limitations: [] },
  };
  const report = { checked_at: '2026-01-01', matches: [], semantic: { matches: [] }, limitations: [] };
  const load = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ ...report, diagnostics: [scene] }))
    .mockResolvedValueOnce(
      Response.json({
        ...report,
        diagnostics: [
          {
            ...scene,
            instruction_hints: { count: 1, examples: [{ start: 5, end: 5 + quote.length, quote }] },
          },
        ],
      }),
    );
  vi.stubGlobal('fetch', load);
  render(<Originality base="/book" />);
  fireEvent.click(screen.getByText('Совпадения, повторы и ритм'));
  const button = screen.getByText('Последний сохранённый отчёт');
  fireEvent.click(button);
  expect(await screen.findByText(/нет полной диагностики/)).toBeTruthy();
  fireEvent.click(button);
  expect(await screen.findByText('Символы 6–' + (5 + quote.length) + ' · ' + quote)).toBeTruthy();
  expect(screen.queryByText(/нет полной диагностики/)).toBeNull();
  expect(load).toHaveBeenCalledTimes(2);
});
