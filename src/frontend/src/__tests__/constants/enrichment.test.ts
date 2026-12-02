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

/**
 * The subcategory taxonomy exists byte-identically in six places across two
 * repos. These assertions are this repo's half of holding that line, plus one
 * cross-language pin against the committed oracle fixture the backend authors.
 */

/**
 * Per category, label-alphabetical (also slug-alphabetical), categories in the
 * job_categories order. Typed out by hand: the independence is the assertion.
 */
const CANONICAL_BY_PARENT: Record<string, string[]> = {
  software_engineering: [
    'ai_engineering',
    'ai_research',
    'backend',
    'data_engineering',
    'devops_sre',
    'embedded_systems',
    'forward_deployed',
    'frontend',
    'full_stack',
    'growth_engineering',
    'infrastructure_platform',
    'low_level_systems',
    'ml_engineering',
    'mobile',
    'product_engineering',
    'qa_testing',
    'quantitative',
    'robotics_autonomy',
    'security',
  ],
  hardware_engineer: [
    'electrical_hardware',
    'hardware_test',
    'manufacturing_process',
    'mechanical',
    'rf_wireless',
    'silicon_design',
    'silicon_verification',
    'systems_engineering',
  ],
  design: ['product_design', 'ux_research'],
  growth: ['brand_content_comms', 'demand_gen_field', 'performance_lifecycle', 'product_marketing'],
  business_ops: [
    'accounting',
    'customer_success_support',
    'finance',
    'legal_compliance',
    'program_project_mgmt',
    'recruiting',
    'sales',
    'solutions_engineering',
    'supply_chain_procurement',
  ],
};
const CANONICAL_SLUGS = Object.values(CANONICAL_BY_PARENT).flat();

describe('FALLBACK_SUBCATEGORIES', () => {
  it('has exactly forty-two entries', () => {
    expect(FALLBACK_SUBCATEGORIES).toHaveLength(42);
  });

  it('matches the canonical slug list IN ORDER', () => {
    // Ordered equality, not set equality: it freezes the enum against a typo,
    // a re-order, and a silent drop all at once.
    expect(FALLBACK_SUBCATEGORIES.map((o) => o.slug)).toEqual(CANONICAL_SLUGS);
  });

  it('hangs every entry off its own category', () => {
    for (const [parent, slugs] of Object.entries(CANONICAL_BY_PARENT)) {
      expect(
        FALLBACK_SUBCATEGORIES.filter((o) => o.parentSlug === parent).map((o) => o.slug)
      ).toEqual(slugs);
    }
    expect(SUBCATEGORY_PARENT_BY_SLUG['sales']).toBe('business_ops');
    expect(SUBCATEGORY_PARENT_BY_SLUG['backend']).toBe('software_engineering');
    expect(SUBCATEGORY_PARENT_BY_SLUG['product_design']).toBe('design');
    expect(SUBCATEGORY_PARENT_BY_SLUG['ux_research']).toBe('design');
    expect(SUBCATEGORY_PARENT_BY_SLUG['not_a_slug']).toBeUndefined();
  });

  it('carries sortOrder 0..41 with no gaps', () => {
    expect(FALLBACK_SUBCATEGORIES.map((o) => o.sortOrder)).toEqual(
      Array.from({ length: 42 }, (_, i) => i)
    );
  });

  it('is in ascending label order within each category', () => {
    for (const parent of Object.keys(CANONICAL_BY_PARENT)) {
      const labels = FALLBACK_SUBCATEGORIES.filter((o) => o.parentSlug === parent).map(
        (o) => o.label
      );
      const sorted = [...labels].sort((a, b) => a.localeCompare(b));
      expect(labels).toEqual(sorted);
    }
  });

  it('labels quantitative "Quantitative & Trading Systems"', () => {
    // The design mock says "Quantitative & Trading". The MOCK is the odd one
    // out; the decision table is authoritative.
    const quant = FALLBACK_SUBCATEGORIES.find((o) => o.slug === 'quantitative');
    expect(quant?.label).toBe('Quantitative & Trading Systems');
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

describe('FALLBACK_CATEGORIES', () => {
  it('has exactly seven entries, Design in the retired slot 3', () => {
    // `project_manager` was retired by SCHEMA-11 as live drift used by zero
    // listings, and its DELETE renumbered nothing, so 3 sat empty. The
    // `add_design_category` migration INSERTs `design` at 3 (right after
    // Product Manager) and renumbers nothing either: the database holds
    // 0..6, `src/backend/taxonomy.json` records exactly that, and
    // `enrichmentFallbackParity.test.ts` pins this list to that file.
    expect(FALLBACK_CATEGORIES).toHaveLength(7);
    expect(FALLBACK_CATEGORIES.map((o) => o.sortOrder)).toEqual([0, 1, 2, 3, 4, 5, 6]);
    expect(FALLBACK_CATEGORIES.map((o) => o.slug)).toEqual([
      'software_engineering',
      'hardware_engineer',
      'product_manager',
      'design',
      'data_scientist',
      'growth',
      'business_ops',
    ]);
  });

  it('no longer offers project_manager', () => {
    expect(FALLBACK_CATEGORIES.map((o) => o.slug)).not.toContain('project_manager');
  });
});

describe('FACET_LABELS', () => {
  it('resolves every subcategory slug to its label', () => {
    for (const option of FALLBACK_SUBCATEGORIES) {
      expect(FACET_LABELS[option.slug]).toBe(option.label);
    }
  });

  it('resolves slugs whose label is not a de-underscored slug', () => {
    // These are exactly the cases where `slug.split('_').join(' ')` — the chip
    // fallback — would produce the wrong string, so they are what proves the
    // fold is being consulted at all.
    expect(FACET_LABELS['ai_engineering']).toBe('AI Engineering');
    expect(FACET_LABELS['ml_engineering']).toBe('Machine Learning');
    expect(FACET_LABELS['program_project_mgmt']).toBe('Program & Project Management');
  });

  it('labels the design category and its two subcategories', () => {
    expect(FACET_LABELS['design']).toBe('Design');
    expect(FACET_LABELS['product_design']).toBe('Product & UI Design');
    expect(FACET_LABELS['ux_research']).toBe('UX Research');
  });

  it('labels the two halves of the old Finance & Accounting', () => {
    expect(FACET_LABELS['finance']).toBe('Finance');
    expect(FACET_LABELS['accounting']).toBe('Accounting');
    expect(FACET_LABELS['finance_accounting']).toBeUndefined();
  });

  it('still resolves category and level slugs', () => {
    expect(FACET_LABELS['software_engineering']).toBe('Software Engineering');
    expect(FACET_LABELS['senior_plus']).toBe('Staff / Principal');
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
