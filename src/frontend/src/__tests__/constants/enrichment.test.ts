import { describe, it, expect } from 'vitest';
import { loadSubcategoryOracle } from '../subcategoryOracle';
import {
  FACET_LABELS,
  FALLBACK_CATEGORIES,
  FALLBACK_LEVELS,
  FALLBACK_SUBCATEGORIES,
  SUBCATEGORY_FILTER_EXPANSION,
  SUBCATEGORY_PARENT_BY_SLUG,
} from '../../constants/enrichment';

describe('FALLBACK_SUBCATEGORIES', () => {
  it('hangs every entry off its own category', () => {
    expect(SUBCATEGORY_PARENT_BY_SLUG['sales']).toBe('business_ops');
    expect(SUBCATEGORY_PARENT_BY_SLUG['backend']).toBe('software_engineering');
    expect(SUBCATEGORY_PARENT_BY_SLUG['product_design']).toBe('design');
    expect(SUBCATEGORY_PARENT_BY_SLUG['ux_research']).toBe('design');
    expect(SUBCATEGORY_PARENT_BY_SLUG['not_a_slug']).toBeUndefined();
  });

  it('COLLIDES WITH NOTHING in the category or level namespaces', () => {
    // THE INVARIANT FacetTreeMultiSelect's partition depends on. It splits the
    // merged selection by membership in the child slug set, so a subcategory
    // slug equal to a category slug would route selections to the WRONG field,
    // silently, with no error anywhere. This has to stay a test, not a comment.
    const categorySlugs = new Set(FALLBACK_CATEGORIES.map((o) => o.slug));
    const levelSlugs = new Set(FALLBACK_LEVELS.map((o) => o.slug));

    const collisions = FALLBACK_SUBCATEGORIES.map((o) => o.slug).filter(
      (slug) => categorySlugs.has(slug) || levelSlugs.has(slug)
    );
    expect(collisions).toEqual([]);
  });
});

describe('FACET_LABELS', () => {
  it('resolves every subcategory slug to its label', () => {
    for (const option of FALLBACK_SUBCATEGORIES) {
      expect(FACET_LABELS[option.slug]).toBe(option.label);
    }
  });
});

describe('SUBCATEGORY_FILTER_EXPANSION', () => {
  it('widens frontend and backend into full_stack, one-way', () => {
    expect(SUBCATEGORY_FILTER_EXPANSION).toEqual({
      frontend: ['frontend', 'full_stack'],
      backend: ['backend', 'full_stack'],
    });
    expect(SUBCATEGORY_FILTER_EXPANSION['full_stack']).toBeUndefined();
  });

  it('deep-equals the expansion map declared in the BACKEND oracle fixture', () => {
    // THE CROSS-LANGUAGE PIN. One committed file, read by the pytest half of the
    // oracle and by this test, so "the two languages agree" is a mechanical
    // fact rather than two lists someone kept in sync by hand.
    //
    // Resolved by walking UP from the runner's cwd to the first directory that
    // contains `src/backend`, rather than off `import.meta.url`: vitest runs in
    // the jsdom environment, where `import.meta.url` is an http: URL and
    // `fileURLToPath` throws. Walking up is cwd-independent in the way that
    // actually matters — it works from the repo root and from `src/frontend`.
    const oracle = loadSubcategoryOracle();

    expect(SUBCATEGORY_FILTER_EXPANSION).toEqual(oracle.expansion);
  });
});
