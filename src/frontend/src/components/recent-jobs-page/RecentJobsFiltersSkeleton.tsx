import { Skeleton, Stack } from '@mui/material';
import { RESPONSIVE } from '../../config/responsive';
import { SkeletonRegion } from '../shared/Skeletons';
import { useSkeletonAnimation } from '../../hooks/useSkeletonAnimation';

export const FILTERS_LOADING_LABEL = 'Loading filters';

/**
 * Desktop widths of the filter row's controls, in order: Time Window, Job
 * Category, Level, Company type, Location. Each is that control's own
 * `minWidth` (the width it renders at with "All" or nothing picked), so the row
 * keeps its size when the real controls replace these. On a phone the row is a
 * column and every control is full width.
 */
const FILTER_ROW_WIDTHS = [150, 170, 170, 170, 240] as const;

/**
 * Placeholder for the Recent page's keyword input and filter row while
 * `useRecentJobsFiltersReady` is false. Mirrors `RecentJobsFilters`' layout:
 * one full-width input, then a wrapping row of five controls at the same
 * heights (`RESPONSIVE.control.minHeight`) and spacing, so the job list below
 * does not move when the filters arrive. The button row is NOT here: the
 * buttons render their own skeletons while they settle.
 */
export function RecentJobsFiltersSkeleton() {
  const animation = useSkeletonAnimation();
  const controlSx = (width: number | string) => ({
    width: { xs: '100%', sm: width },
    height: RESPONSIVE.control.minHeight,
  });

  return (
    <SkeletonRegion label={FILTERS_LOADING_LABEL}>
      <Stack spacing={RESPONSIVE.spacing.filterSpacing} data-testid="recent-jobs-filters-skeleton">
        <Skeleton variant="rounded" animation={animation} sx={controlSx('100%')} />
        <Stack
          direction={{ xs: 'column', sm: 'row' }}
          spacing={RESPONSIVE.spacing.filterSpacing}
          useFlexGap
          flexWrap="wrap"
        >
          {FILTER_ROW_WIDTHS.map((width, i) => (
            <Skeleton key={i} variant="rounded" animation={animation} sx={controlSx(width)} />
          ))}
        </Stack>
      </Stack>
    </SkeletonRegion>
  );
}
