// @vitest-environment jsdom
import { afterEach, expect, it } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { ProjectDescription } from './ProjectDescription';

afterEach(cleanup);
it('keeps a long project brief available without pushing the work board down', () => {
  const description = 'Описание проекта. '.repeat(30);
  render(<ProjectDescription description={description} />);
  expect(screen.getByText('Описание проекта').closest('details')?.open).toBe(false);
  expect(screen.getByText(description.trim()).textContent).toBe(description);
});

it('keeps a short description visible', () => {
  render(<ProjectDescription description="Краткая идея" />);
  expect(screen.getByText('Краткая идея')).toBeTruthy();
  expect(screen.queryByText('Описание проекта')).toBeNull();
});
