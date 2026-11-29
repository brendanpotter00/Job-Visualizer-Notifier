import type {
  EnrichmentCount,
  EnrichmentJobsArgs,
  EnrichmentSummary,
} from '../../../features/admin/adminApi';
import { FACET_LABELS } from '../../../constants/enrichment';

/**
 * What the ledger has selected, which is also what the jobs list shows:
 * everything, one category, one of its subcategories, or its jobs with no
 * subcategory.
 */
export type LedgerSelection =
  | { kind: 'all' }
  | { kind: 'category'; category: string }
  | { kind: 'subcategory'; category: string; subcategory: string }
  | { kind: 'none'; category: string };

export const ALL_SELECTED: LedgerSelection = { kind: 'all' };

export function facetLabel(slug: string): string {
  return FACET_LABELS[slug] ?? slug;
}

/** A stable string per selection: equality, React keys, the list's remount key. */
export function selectionKey(selection: LedgerSelection): string {
  switch (selection.kind) {
    case 'all':
      return 'all';
    case 'category':
      return `category:${selection.category}`;
    case 'subcategory':
      return `subcategory:${selection.category}:${selection.subcategory}`;
    case 'none':
      return `none:${selection.category}`;
  }
}

/** The category whose subcategory rows are showing, if any. */
export function openCategory(selection: LedgerSelection): string | undefined {
  return selection.kind === 'all' ? undefined : selection.category;
}

/** The selection as jobs-listing query args. */
export function selectionArgs(
  selection: LedgerSelection
): Pick<EnrichmentJobsArgs, 'category' | 'subcategory' | 'noSubcategory'> {
  switch (selection.kind) {
    case 'all':
      return {};
    case 'category':
      return { category: selection.category };
    case 'subcategory':
      return { category: selection.category, subcategory: selection.subcategory };
    case 'none':
      return { category: selection.category, noSubcategory: true };
  }
}

/** How the summary line and the empty state name the selection. */
export function selectionName(selection: LedgerSelection): string {
  switch (selection.kind) {
    case 'all':
      return 'all categories';
    case 'category':
      return facetLabel(selection.category);
    case 'subcategory':
      return `${facetLabel(selection.category)} · ${facetLabel(selection.subcategory)}`;
    case 'none':
      return `${facetLabel(selection.category)} with no subcategory`;
  }
}

/** The ledger's counts for the selection; null when the summary has no such row. */
export function selectionCounts(
  summary: EnrichmentSummary,
  selection: LedgerSelection
): EnrichmentCount | null {
  if (selection.kind === 'all') return summary;
  const category = summary.categories.find((c) => c.slug === selection.category);
  if (!category) return null;
  switch (selection.kind) {
    case 'category':
      return category;
    case 'subcategory':
      return category.subcategories.find((s) => s.slug === selection.subcategory) ?? null;
    case 'none':
      return category.noSubcategory;
  }
}
