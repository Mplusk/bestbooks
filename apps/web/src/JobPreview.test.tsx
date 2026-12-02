// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { JobPreview } from './JobPreview';

describe('job preview stream', () => {
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });
  it('refreshes the saved snapshot for replayed events and closes on terminal status', () => {
    vi.useFakeTimers();
    const instances: MockStream[] = [];
    class MockStream {
      onmessage: (() => void) | null = null;
      onopen: (() => void) | null = null;
      close = vi.fn();
      constructor(public url: string) {
        instances.push(this);
      }
    }
    vi.stubGlobal('EventSource', MockStream);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    const view = render(
      <QueryClientProvider client={client}>
        <JobPreview id="one" status="running" preview="Текст" />
      </QueryClientProvider>,
    );
    expect(instances[0].url).toBe('/api/v1/jobs/one/events');
    act(() => {
      instances[0].onmessage?.();
      instances[0].onmessage?.();
      vi.advanceTimersByTime(300);
    });
    expect(invalidate).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Текст').textContent).toBe('Текст');
    view.rerender(
      <QueryClientProvider client={client}>
        <JobPreview id="one" status="succeeded" preview="Текст" />
      </QueryClientProvider>,
    );
    expect(instances[0].close).toHaveBeenCalledOnce();
    expect(instances).toHaveLength(1);
  });
});
