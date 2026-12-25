import { Stack, Divider } from '@mui/material';
import { MetricCard } from './MetricCard';
import { RESPONSIVE } from '../../../config/responsive';

interface MetricsRowProps {
  jobsLast3Days: number;
  jobsLast24Hours: number;
  jobsLast12Hours: number;
}

/**
 * Pure presentational component for displaying all job metrics in a row.
 *
 * Deliberately RECENCY ONLY: every tile answers how much hiring is happening lately. By the
 * owner's decision there is no total-jobs tile, so do not add one as an omission.
 */
export function MetricsRow({ jobsLast3Days, jobsLast24Hours, jobsLast12Hours }: MetricsRowProps) {
  return (
    <Stack
      direction="row"
      spacing={RESPONSIVE.spacing.rowSpacing}
      divider={<Divider orientation="vertical" flexItem />}
      sx={{ mb: { xs: 2, sm: 3 } }}
    >
      <MetricCard value={jobsLast3Days} label="Past 3 Days" dense />
      <MetricCard value={jobsLast24Hours} label="Past 24 Hours" dense />
      <MetricCard value={jobsLast12Hours} label="Past 12 Hours" dense />
    </Stack>
  );
}
