import Paper from '@mui/material/Paper';
import Table from '@mui/material/Table';
import TableBody from '@mui/material/TableBody';
import TableCell from '@mui/material/TableCell';
import TableContainer from '@mui/material/TableContainer';
import TableHead from '@mui/material/TableHead';
import TableRow from '@mui/material/TableRow';
import Typography from '@mui/material/Typography';
import { format } from 'date-fns';
import type { EmailDigestStats } from '../../../features/admin/adminApi';
import { RESPONSIVE, TABLE_SCROLL_SX } from '../../../config/responsive';
import { ChartSkeleton } from '../../../components/shared/LoadingIndicator';
import {
  SectionSkeleton,
  SkeletonRegion,
  TableSkeleton,
  TextSkeleton,
} from '../../../components/shared/Skeletons';
import { ErrorState } from '../../../components/shared/ErrorDisplay';
import { extractErrorMessage } from '../../../lib/errors';
import { EmailClicksChart } from './EmailClicksChart';

/** The window the section shows; the endpoint's own default. */
export const EMAIL_CLICKS_DAYS = 30;

const TITLE = 'Email clicks';
const TOP_CLICKER_COLUMNS = ['User', 'Clicks', 'Emails sent', 'Last click'] as const;
const CHART_HEIGHT = {
  xs: RESPONSIVE.adminChart.height.compact,
  sm: RESPONSIVE.adminChart.height.default,
} as const;
const SECTION_SX = { p: RESPONSIVE.spacing.paperPadding, mb: RESPONSIVE.spacing.sectionMarginB };

function count(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString()} ${n === 1 ? one : many}`;
}

function formatLastClick(iso: string | null): string {
  if (!iso) return '—';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? '—' : format(date, 'MMM d, h:mm a');
}

/** The section's placeholder: its real title, a chart block and the table's real headers. */
export function EmailClicksSkeleton() {
  return (
    <SectionSkeleton title={TITLE}>
      <TextSkeleton lines={1} lastLineWidth="50%" sx={{ mb: 2 }} />
      <ChartSkeleton height={CHART_HEIGHT} />
      <TableSkeleton columns={TOP_CLICKER_COLUMNS} rows={3} surface="none" />
    </SectionSkeleton>
  );
}

interface EmailClicksSectionProps {
  stats: EmailDigestStats | undefined;
  isLoading: boolean;
  error: unknown;
  onRetry: () => void;
}

/**
 * "Email clicks" on Admin · Users: the daily digest's clicks per day (link
 * scanners left out) with sends as a second line, and the users who click most.
 * It loads, fails and retries on its own, so an outage here never hides the
 * signups or the roster.
 */
export function EmailClicksSection({ stats, isLoading, error, onRetry }: EmailClicksSectionProps) {
  if (error) {
    return (
      <Paper variant="outlined" sx={SECTION_SX}>
        <Typography variant="h6" component="h2" gutterBottom>
          {TITLE}
        </Typography>
        <ErrorState
          inline
          message={extractErrorMessage(error, 'Failed to load email clicks')}
          onRetry={onRetry}
        />
      </Paper>
    );
  }

  if (isLoading || !stats) {
    return (
      <SkeletonRegion label="Loading email clicks…">
        <EmailClicksSkeleton />
      </SkeletonRegion>
    );
  }

  const { days, daily, topUsers, totals } = stats;
  const scannerClicks = totals.clicksAll - totals.clicks;

  return (
    <Paper variant="outlined" sx={SECTION_SX}>
      <Typography variant="h6" component="h2" gutterBottom>
        {TITLE}
      </Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
        Last {days} days: {count(totals.clicks, 'click')} from{' '}
        {count(totals.uniqueClickers, 'person', 'people')} on {count(totals.sends, 'email')}.
        {scannerClicks > 0 && ` Not counted: ${count(scannerClicks, 'click')} from link scanners.`}
      </Typography>

      <EmailClicksChart daily={daily} />

      <Typography variant="subtitle2" component="h3" sx={{ mt: 3, mb: 1 }}>
        Top clickers
      </Typography>
      <TableContainer sx={TABLE_SCROLL_SX}>
        <Table size="small" aria-label="Top clickers">
          <TableHead>
            <TableRow>
              <TableCell>User</TableCell>
              <TableCell align="right">Clicks</TableCell>
              <TableCell align="right">Emails sent</TableCell>
              <TableCell align="right">Last click</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {topUsers.map((u) => (
              <TableRow key={u.userId}>
                <TableCell>{u.displayName ?? u.email}</TableCell>
                <TableCell align="right">{u.clicks.toLocaleString()}</TableCell>
                <TableCell align="right">{u.sends.toLocaleString()}</TableCell>
                <TableCell align="right" sx={{ color: 'text.secondary' }}>
                  {formatLastClick(u.lastClickAt)}
                </TableCell>
              </TableRow>
            ))}
            {topUsers.length === 0 && (
              <TableRow>
                <TableCell colSpan={TOP_CLICKER_COLUMNS.length} sx={{ color: 'text.secondary' }}>
                  No clicks in the last {days} days
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </TableContainer>
    </Paper>
  );
}
