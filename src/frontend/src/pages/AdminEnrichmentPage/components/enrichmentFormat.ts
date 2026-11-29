import type { EnrichmentLowConfidenceRow } from '../../../features/admin/adminApi';

/** Header labels of the low-confidence table, shared with its skeleton. */
export const TABLE_COLUMNS = ['Job', 'Score', 'Labels', ''] as const;

/** The confident share of a category bar. The doubtful share is black. */
export const BAR_FOG = '#d6d6d6';

/** A 0–1 score at fixed precision: 0.7 -> "0.7" (digits=1), 0.2902 -> "0.29". */
export function formatScore(value: number, digits = 2): string {
  return value.toFixed(digits);
}

/**
 * True when the row's score was capped because the job had no description.
 *
 * The labeller scores a row as the LOWER of its category and level
 * probabilities, then caps a title-only row at 0.5. So a score clearly below
 * both probabilities can only be that cap. The probabilities are parsed from
 * text rounded to 2 places, hence the small margin.
 */
export function isTitleOnly(row: EnrichmentLowConfidenceRow): boolean {
  const { classifyConfidence, categoryConfidence, levelConfidence } = row;
  if (classifyConfidence == null || categoryConfidence == null || levelConfidence == null) {
    return false;
  }
  return Math.min(categoryConfidence, levelConfidence) - classifyConfidence > 0.006;
}
