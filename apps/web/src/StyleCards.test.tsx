import { expect, it } from 'vitest';
import { deriveStyle } from './StyleCards';
it('uses local sample statistics and makes no claim about the author', () => {
  expect(deriveStyle('...')).toEqual({});
  const draft = deriveStyle('— Дождь?\nПод окном звенело стекло.');
  expect(draft.complexity).toContain('2.5');
  expect(draft.dialogue_share).toContain('1 из 2');
  expect(draft.rhythm).toContain('2 из 2');
});
