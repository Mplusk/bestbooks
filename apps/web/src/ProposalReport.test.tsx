// @vitest-environment jsdom
import { afterEach, expect, it } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { ProposalReport } from './ProposalReport';

afterEach(cleanup);
it('explains why an independent proposal review was inconclusive', () => {
  render(<ProposalReport output={{ canon: { status: 'INCONCLUSIVE', reason: 'Не определено время события' }, findings: [{description: 'Требуется уточнение', quote: 'На другой день'}] }} />);
  expect(screen.getByText(/Недостаточно данных/)).toBeTruthy();
  expect(screen.getByText(/Не определено время события/)).toBeTruthy();
  expect(screen.getByText(/На другой день/)).toBeTruthy();
});
