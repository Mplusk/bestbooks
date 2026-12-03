// @vitest-environment jsdom
import { it, expect, vi, afterEach } from 'vitest';
import { cleanup, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { ReplaceModels } from './ReplaceModels';
import * as api from './api';
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});
it.each(['supported', 'permission'])(
  'only stages the exact tested model after all probes succeed (%s)',
  async (result) => {
    const probe = vi
      .spyOn(api, 'api')
      .mockResolvedValueOnce({ result: 'supported' })
      .mockResolvedValueOnce({ result });
    const change = vi.fn();
    const b = {
      connection_id: 'a',
      model: 'old',
      family: 'responses',
      output_limit: 1024,
    };
    const m = {
      id: 'new',
      state: 'available',
      input_limit: null,
      output_limit: null,
      methods: [],
    };
    render(
      <ReplaceModels
        bindings={{ writer: b, editor: b, embeddings: b }}
        cache={{ a: [m] }}
        labels={{}}
        change={change}
      />,
    );
    const field = screen.getByLabelText(/Новая модель/);
    fireEvent.change(field, { target: { value: 'new' } });
    fireEvent.click(screen.getByText(/Проверить new/));
    await waitFor(() =>
      expect(screen.getByRole('status', { hidden: true }).textContent).toContain('structured — ' + result),
    );
    expect(probe).toHaveBeenCalledTimes(2);
    expect(change).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText(/Внести new/));
    expect(change).toHaveBeenCalledTimes(result === 'supported' ? 2 : 0);
    if (result === 'supported') expect(change).toHaveBeenCalledWith('writer', { ...b, model: 'new' });
    fireEvent.change(field, { target: { value: 'unknown' } });
    expect(screen.getByText(/Внести unknown/).hasAttribute('disabled')).toBe(true);
  },
);
