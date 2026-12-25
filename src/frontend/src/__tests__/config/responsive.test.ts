import { describe, it, expect } from 'vitest';
import { RESPONSIVE, TABLE_SCROLL_SX } from '../../config/responsive';

type Token = Record<string, unknown>;

const TOKEN_KEYS = ['xs', 'sm', 'compact', 'default'];

/** Every leaf token of a RESPONSIVE-shaped object with its path; flat scalars are skipped. */
function collectTokens(node: Token, prefix = ''): [path: string, token: Token][] {
  return Object.entries(node).flatMap(([key, value]) => {
    if (typeof value !== 'object' || value === null || Array.isArray(value)) return [];
    const token = value as Token;
    const path = prefix + key;
    return TOKEN_KEYS.some((k) => k in token) ? [[path, token]] : collectTokens(token, `${path}.`);
  });
}

const TOKENS = collectTokens(RESPONSIVE as unknown as Token);

describe('RESPONSIVE token invariants', () => {
  it('every compact value is smaller-or-equal to its default (mobile never grows)', () => {
    const grown = TOKENS.filter(
      ([, { compact, default: def }]) =>
        typeof compact === 'number' && typeof def === 'number' && compact > def
    );
    expect(grown).toEqual([]);
  });

  it('every xs/sm token is exactly { xs, sm }, except the known multi-breakpoint ones', () => {
    // A token that leaves out `sm` leaks its phone value onto desktop.
    const other = TOKENS.filter(
      ([, token]) =>
        ('xs' in token || 'sm' in token) &&
        !('compact' in token) &&
        Object.keys(token).sort().join() !== 'sm,xs'
    ).map(([path]) => path);
    expect(other).toEqual([
      'curatedCard.gridItemSize',
      'landingProto.rotatingCardMinHeight',
      'landingProto.freshJobsSkeletonMinHeight',
    ]);
  });
});

describe('TABLE_SCROLL_SX', () => {
  it('is the containing block of its absolutely positioned descendants', () => {
    // Without it a visually hidden header label escapes the scroller and
    // widens the whole page on a phone (the 2026-11-29 enrichment bug).
    expect(TABLE_SCROLL_SX.position).toBe('relative');
  });
});
