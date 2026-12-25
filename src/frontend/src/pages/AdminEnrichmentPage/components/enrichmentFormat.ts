import type {
  EnrichmentJobRow,
  EnrichmentJobSortKey,
  EnrichmentSortDirection,
} from '../../../features/admin/adminApi';

/** Header labels of the jobs table, shared with its skeleton. */
export const TABLE_COLUMNS = ['Job', 'Score', 'Labels', 'Subcategory', 'Posted', ''] as const;

/** The confident share of a ledger bar. The doubtful share is black. */
export const BAR_FOG = '#d6d6d6';

/** A 0–1 score at fixed precision: 0.7 -> "0.7" (digits=1), 0.2902 -> "0.29". */
export function formatScore(value: number, digits = 2): string {
  return value.toFixed(digits);
}

/**
 * The posted date, e.g. "Nov 12, 2026". Read in UTC: a board that publishes a
 * date (no time) is stored at midnight UTC, which a local reading would show
 * as the day before anywhere west of Greenwich.
 */
export function formatPosted(iso: string): string {
  return new Date(iso).toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    timeZone: 'UTC',
  });
}

/**
 * True when the row's score was capped because the job had no description and
 * its title states no level.
 *
 * The labeller scores a row as the LOWER of its category and level
 * probabilities, then caps such a row at 0.5. So a score clearly below
 * both probabilities can only be that cap. The probabilities are parsed from
 * text rounded to 2 places, hence the small margin.
 */
export function isTitleOnly(row: EnrichmentJobRow): boolean {
  const { classifyConfidence, categoryConfidence, levelConfidence } = row;
  if (classifyConfidence == null || categoryConfidence == null || levelConfidence == null) {
    return false;
  }
  return Math.min(categoryConfidence, levelConfidence) - classifyConfidence > 0.006;
}

export interface JobSort {
  key: EnrichmentJobSortKey;
  dir: EnrichmentSortDirection;
}

/** Least sure first: the list exists to find labels worth a second look. */
export const DEFAULT_SORT: JobSort = { key: 'score', dir: 'asc' };

/**
 * The direction a column starts in when a header is first clicked: the
 * doubtful end for the two confidences, the newest end for the posted date.
 */
export const FIRST_DIRECTION: Record<EnrichmentJobSortKey, EnrichmentSortDirection> = {
  score: 'asc',
  subcategory: 'asc',
  posted: 'desc',
};

/** Every sort, as the phone's sort menu offers it (the table uses its headers). */
export const SORT_OPTIONS: readonly { value: string; label: string; sort: JobSort }[] = [
  { value: 'score:asc', label: 'Least sure first', sort: { key: 'score', dir: 'asc' } },
  { value: 'score:desc', label: 'Most sure first', sort: { key: 'score', dir: 'desc' } },
  {
    value: 'subcategory:asc',
    label: 'Subcategory: least sure',
    sort: { key: 'subcategory', dir: 'asc' },
  },
  {
    value: 'subcategory:desc',
    label: 'Subcategory: most sure',
    sort: { key: 'subcategory', dir: 'desc' },
  },
  { value: 'posted:desc', label: 'Newest posted', sort: { key: 'posted', dir: 'desc' } },
  { value: 'posted:asc', label: 'Oldest posted', sort: { key: 'posted', dir: 'asc' } },
];

export function sortValue(sort: JobSort): string {
  return `${sort.key}:${sort.dir}`;
}

/** The sort as the end of the section's summary line, e.g. "newest posted first". */
export function sortPhrase(sort: JobSort): string {
  switch (sort.key) {
    case 'score':
      return sort.dir === 'asc' ? 'least sure first' : 'most sure first';
    case 'subcategory':
      return sort.dir === 'asc' ? 'subcategory least sure first' : 'subcategory most sure first';
    case 'posted':
      return sort.dir === 'desc' ? 'newest posted first' : 'oldest posted first';
  }
}
