/**
 * Enrichment facet constants.
 *
 * The dropdown OPTIONS are data-driven (GET /api/jobs/facets, seeded from the
 * backend's job_categories / job_subcategories / job_levels dimensions) — these
 * constants carry
 * only what must work before/without that fetch: the client-side level-filter
 * expansion and a fallback option set mirroring the migration seed.
 */
import type { FacetOption } from '../types';

/**
 * Client-side mirror of the backend's `_LEVEL_FILTER_EXPANSION`
 * (src/backend/api/services/database.py): selecting 'entry' must also surface
 * new_grad jobs (new_grad ⊂ entry). Selecting 'new_grad' stays exact. If the
 * hierarchy ever grows, prefer deriving this from the facets endpoint's
 * `parentSlug` (see buildLevelExpansion) — this constant is the cold-start
 * fallback.
 */
export const LEVEL_FILTER_EXPANSION: Record<string, string[]> = {
  entry: ['entry', 'new_grad'],
};

declare const EXPANSION_EDGE: unique symbol;

/**
 * A facet whose `parentSlug` is an **EXPANSION** edge, branded so it is
 * NOMINALLY distinct from a plain `FacetOption`.
 *
 * ⚠ THE PROJECT HAS TWO INCOMPATIBLE MEANINGS FOR `parentSlug`, AND THEY ARE
 * STRUCTURALLY IDENTICAL:
 *
 * | dimension     | `parentSlug` means | selecting the parent...                |
 * |---------------|--------------------|----------------------------------------|
 * | levels        | EXPANSION          | must ALSO match every child (new_grad ⊂ entry) |
 * | subcategories | GROUPING           | must match NOTHING extra — the parent is a category, the children are specialties within it |
 *
 * `facets.subcategories` is a `FacetOption[]` whose every entry carries its
 * category as `parentSlug`. Handed to the expansion builder it type-checks
 * perfectly and turns one Software Engineering selection into a nineteen-slug
 * OR — silently widening every user's filter. The brand is what
 * stops that from being a plain assignment; reaching for
 * {@link asExpansionFacets} makes it a NAMED, greppable claim instead.
 */
export type ExpansionFacetOption = FacetOption & {
  readonly [EXPANSION_EDGE]: 'expansion';
};

/**
 * Assert that these facets carry EXPANSION edges (see
 * {@link ExpansionFacetOption}). Type-only — nothing to strip at runtime.
 *
 * ⚠ Legitimate for `facets.levels` and `FALLBACK_LEVELS`. NEVER for
 * `facets.subcategories`: those edges group, they do not expand.
 */
export function asExpansionFacets(options: FacetOption[]): ExpansionFacetOption[] {
  return options as ExpansionFacetOption[];
}

/**
 * Derive the expansion map from the live facets (parentSlug edges), so a
 * taxonomy migration that adds a hierarchy level doesn't need a frontend
 * change. Falls back to LEVEL_FILTER_EXPANSION semantics: parent -> itself +
 * all children.
 */
export function buildLevelExpansion(
  levels: ExpansionFacetOption[],
): Record<string, string[]> {
  const expansion: Record<string, string[]> = {};
  for (const level of levels) {
    if (level.parentSlug) {
      (expansion[level.parentSlug] ??= [level.parentSlug]).push(level.slug);
    }
  }
  return Object.keys(expansion).length > 0 ? expansion : LEVEL_FILTER_EXPANSION;
}

/**
 * Fallback category options (mirrors the migration seed) until facets load.
 *
 * ⚠ NO `project_manager`. It was retired by the
 * `retire_project_manager_category` migration (SCHEMA-11): the dimension row
 * and the `enrichment_category` FK target are both gone, so offering it here
 * would put a dead option in every dropdown that falls back — any
 * `/api/jobs/facets` FETCH FAILURE, which `getFacets`'s additive normalization
 * does not cover (that only handles a MISSING `subcategories` key). Selecting
 * it returns nothing, with no error to explain why. Its `sort_order` 3 was a
 * gap until the `add_design_category` migration put `design` there, right
 * after Product Manager.
 *
 * This list is the FIFTH copy of the taxonomy and the only one outside
 * SCHEMA-15's four-way backend check. `enrichmentFallbackParity.test.ts` pins
 * it to `src/backend/taxonomy.json` — do not edit either one alone.
 */
export const FALLBACK_CATEGORIES: FacetOption[] = [
  { slug: 'software_engineering', label: 'Software Engineering', sortOrder: 0 },
  { slug: 'hardware_engineer', label: 'Hardware Engineer', sortOrder: 1 },
  { slug: 'product_manager', label: 'Product Manager', sortOrder: 2 },
  { slug: 'design', label: 'Design', sortOrder: 3 },
  { slug: 'data_scientist', label: 'Data Scientist', sortOrder: 4 },
  { slug: 'growth', label: 'Growth', sortOrder: 5 },
  { slug: 'business_ops', label: 'Business Ops', sortOrder: 6 },
];

/**
 * Fallback level options (mirrors the migration seed) until facets load. Also
 * pinned to `taxonomy.json` by `enrichmentFallbackParity.test.ts`, `parentSlug`
 * included — those edges drive the level-filter expansion below.
 * `intern` is standalone (parentSlug null) — it sorts first and does NOT expand
 * into any other filter, so LEVEL_FILTER_EXPANSION above is unchanged.
 */
export const FALLBACK_LEVELS: FacetOption[] = [
  { slug: 'intern', label: 'Intern', sortOrder: 0, parentSlug: null },
  { slug: 'new_grad', label: 'New Grad', sortOrder: 1, parentSlug: 'entry' },
  { slug: 'entry', label: 'Entry', sortOrder: 2, parentSlug: null },
  { slug: 'mid', label: 'Mid', sortOrder: 3, parentSlug: null },
  { slug: 'senior', label: 'Senior', sortOrder: 4, parentSlug: null },
  { slug: 'senior_plus', label: 'Staff / Principal', sortOrder: 5, parentSlug: null },
  { slug: 'manager', label: 'Manager', sortOrder: 6, parentSlug: null },
];

/**
 * Fallback subcategory options (mirrors the migration seeds' final state:
 * `3aefc179b7a2`'s `SUBCATEGORY_ROWS`).
 *
 * FORTY-TWO across five categories: Software Engineering (19), Hardware
 * Engineer (8), Design (2), Growth (4) and Business Ops (9). Product Manager
 * and Data Scientist have none. ONE dense `sortOrder`: category order, then
 * label-alphabetical (also slug-alphabetical) within the category.
 * `parentSlug` names the category each one belongs to.
 *
 * BYTE-BOUND. This list must match, exactly:
 *   1. the backend seed migrations (`job_subcategories`)
 *   2. `enrichment_writer.SUBCATEGORIES_BY_CATEGORY`
 *   3. THIS constant
 *   4. `src/backend/taxonomy.json` (generated from 1 and 2)
 * The Decider rubric (`src/backend/api/data/decider_rubric.json`) asks exactly
 * these. Parity tests on both sides are what hold that line.
 *
 * Used where the live facets are unavailable (chip labels, the client-side
 * filter's parent map). The filter bars deliberately do NOT fall back to this
 * list for the subcategory dimension — they use `facets?.subcategories ?? []`,
 * so an empty catalog renders no child rows rather than a tree that expands
 * into options the server has never heard of.
 */
export const FALLBACK_SUBCATEGORIES: FacetOption[] = [
  // Software Engineering
  { slug: 'ai_engineering', label: 'AI Engineering', sortOrder: 0, parentSlug: 'software_engineering' },
  { slug: 'ai_research', label: 'AI Research', sortOrder: 1, parentSlug: 'software_engineering' },
  { slug: 'backend', label: 'Backend', sortOrder: 2, parentSlug: 'software_engineering' },
  { slug: 'data_engineering', label: 'Data Engineering', sortOrder: 3, parentSlug: 'software_engineering' },
  { slug: 'devops_sre', label: 'DevOps & Site Reliability', sortOrder: 4, parentSlug: 'software_engineering' },
  { slug: 'embedded_systems', label: 'Embedded Systems', sortOrder: 5, parentSlug: 'software_engineering' },
  { slug: 'forward_deployed', label: 'Forward Deployed', sortOrder: 6, parentSlug: 'software_engineering' },
  { slug: 'frontend', label: 'Frontend', sortOrder: 7, parentSlug: 'software_engineering' },
  { slug: 'full_stack', label: 'Full Stack', sortOrder: 8, parentSlug: 'software_engineering' },
  { slug: 'growth_engineering', label: 'Growth Engineering', sortOrder: 9, parentSlug: 'software_engineering' },
  { slug: 'infrastructure_platform', label: 'Infrastructure & Platform', sortOrder: 10, parentSlug: 'software_engineering' },
  { slug: 'low_level_systems', label: 'Low-Level Systems', sortOrder: 11, parentSlug: 'software_engineering' },
  { slug: 'ml_engineering', label: 'Machine Learning', sortOrder: 12, parentSlug: 'software_engineering' },
  { slug: 'mobile', label: 'Mobile', sortOrder: 13, parentSlug: 'software_engineering' },
  { slug: 'product_engineering', label: 'Product Engineering', sortOrder: 14, parentSlug: 'software_engineering' },
  { slug: 'qa_testing', label: 'QA & Testing', sortOrder: 15, parentSlug: 'software_engineering' },
  { slug: 'quantitative', label: 'Quantitative & Trading Systems', sortOrder: 16, parentSlug: 'software_engineering' },
  { slug: 'robotics_autonomy', label: 'Robotics & Autonomy', sortOrder: 17, parentSlug: 'software_engineering' },
  { slug: 'security', label: 'Security', sortOrder: 18, parentSlug: 'software_engineering' },
  // Hardware Engineer
  { slug: 'electrical_hardware', label: 'Electrical Hardware', sortOrder: 19, parentSlug: 'hardware_engineer' },
  { slug: 'hardware_test', label: 'Hardware Test & Reliability', sortOrder: 20, parentSlug: 'hardware_engineer' },
  { slug: 'manufacturing_process', label: 'Manufacturing & Process', sortOrder: 21, parentSlug: 'hardware_engineer' },
  { slug: 'mechanical', label: 'Mechanical Engineering', sortOrder: 22, parentSlug: 'hardware_engineer' },
  { slug: 'rf_wireless', label: 'RF & Wireless', sortOrder: 23, parentSlug: 'hardware_engineer' },
  { slug: 'silicon_design', label: 'Silicon Design', sortOrder: 24, parentSlug: 'hardware_engineer' },
  { slug: 'silicon_verification', label: 'Silicon Verification', sortOrder: 25, parentSlug: 'hardware_engineer' },
  { slug: 'systems_engineering', label: 'Systems Engineering', sortOrder: 26, parentSlug: 'hardware_engineer' },
  // Design
  { slug: 'product_design', label: 'Product & UI Design', sortOrder: 27, parentSlug: 'design' },
  { slug: 'ux_research', label: 'UX Research', sortOrder: 28, parentSlug: 'design' },
  // Growth
  { slug: 'brand_content_comms', label: 'Brand, Content & Comms', sortOrder: 29, parentSlug: 'growth' },
  { slug: 'demand_gen_field', label: 'Demand Gen & Field Marketing', sortOrder: 30, parentSlug: 'growth' },
  { slug: 'performance_lifecycle', label: 'Performance & Lifecycle Marketing', sortOrder: 31, parentSlug: 'growth' },
  { slug: 'product_marketing', label: 'Product Marketing', sortOrder: 32, parentSlug: 'growth' },
  // Business Ops
  { slug: 'accounting', label: 'Accounting', sortOrder: 33, parentSlug: 'business_ops' },
  { slug: 'customer_success_support', label: 'Customer Success & Support', sortOrder: 34, parentSlug: 'business_ops' },
  { slug: 'finance', label: 'Finance', sortOrder: 35, parentSlug: 'business_ops' },
  { slug: 'legal_compliance', label: 'Legal & Compliance', sortOrder: 36, parentSlug: 'business_ops' },
  { slug: 'program_project_mgmt', label: 'Program & Project Management', sortOrder: 37, parentSlug: 'business_ops' },
  { slug: 'recruiting', label: 'Recruiting', sortOrder: 38, parentSlug: 'business_ops' },
  { slug: 'sales', label: 'Sales', sortOrder: 39, parentSlug: 'business_ops' },
  { slug: 'solutions_engineering', label: 'Solutions Engineering', sortOrder: 40, parentSlug: 'business_ops' },
  { slug: 'supply_chain_procurement', label: 'Supply Chain & Procurement', sortOrder: 41, parentSlug: 'business_ops' },
];

/**
 * Client-side mirror of the backend's `SUBCATEGORY_FILTER_EXPANSION`
 * (src/backend/api/services/enrichment_writer.py): selecting Frontend or Backend
 * also surfaces Full Stack roles. ONE-WAY — selecting Full Stack stays exact.
 *
 * STATIC, unlike `buildLevelExpansion`'s derived map, and deliberately so:
 * `parentSlug` on a SUBCATEGORY is a GROUPING edge (the row's category), not a
 * filter-expansion edge, and `full_stack` has TWO expansion parents which one
 * self-FK column cannot express. Deriving this from `parentSlug` would expand a
 * category selection into all of its subcategories.
 *
 * SOLE EXPANDER FOR THE CLIENT PATH ONLY. The Recent page filters server-side
 * and sends its selection UNEXPANDED; `services/job_search.py` expands it there.
 * Expanding on both sides would persist `['backend','full_stack']` into the
 * user's saved filters and chips.
 */
export const SUBCATEGORY_FILTER_EXPANSION: Record<string, string[]> = {
  frontend: ['frontend', 'full_stack'],
  backend: ['backend', 'full_stack'],
};

/**
 * Which category each subcategory belongs to (the backend's
 * `enrichment_writer.SUBCATEGORY_PARENT_BY_SLUG`). A subcategory filter narrows
 * only jobs of ITS category; another selected category keeps all its jobs (see
 * `matchesSubcategory`). An unknown slug has no entry and narrows nothing.
 */
export const SUBCATEGORY_PARENT_BY_SLUG: Readonly<Record<string, string>> = Object.fromEntries(
  FALLBACK_SUBCATEGORIES.map((option) => [option.slug, option.parentSlug ?? ''])
);

/**
 * The category whose specialties onboarding offers. Onboarding's Job Category
 * question only opens Software Engineering (it is built around one accordion),
 * so it keeps its own constant rather than reading the four-parent map.
 */
export const SOFTWARE_ENGINEERING_SLUG = 'software_engineering';

/** Quick slug -> label lookup across every fallback set (chip rendering). */
export const FACET_LABELS: Record<string, string> = Object.fromEntries(
  [...FALLBACK_CATEGORIES, ...FALLBACK_SUBCATEGORIES, ...FALLBACK_LEVELS].map((f) => [
    f.slug,
    f.label,
  ])
);
