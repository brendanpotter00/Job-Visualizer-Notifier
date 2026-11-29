import { useState } from 'react';
import Alert from '@mui/material/Alert';
import Box from '@mui/material/Box';
import Button from '@mui/material/Button';
import Link from '@mui/material/Link';
import Snackbar from '@mui/material/Snackbar';
import Table from '@mui/material/Table';
import TableBody from '@mui/material/TableBody';
import TableCell from '@mui/material/TableCell';
import TableHead from '@mui/material/TableHead';
import TablePagination from '@mui/material/TablePagination';
import TableRow from '@mui/material/TableRow';
import Typography from '@mui/material/Typography';
import {
  useListEnrichmentLowConfidenceQuery,
  useReenrichEnrichmentJobMutation,
  type EnrichmentLowConfidenceRow,
} from '../../../features/admin/adminApi';
import { FACET_LABELS } from '../../../constants/enrichment';
import { SkeletonRegion, TableSkeleton } from '../../../components/shared/Skeletons';
import { ErrorState } from '../../../components/shared/ErrorDisplay';
import { extractErrorMessage } from '../../../lib/errors';
import { TABLE_SCROLL_SX } from '../../../config/responsive';
import { VISUALLY_HIDDEN_SX } from '../../../lib/visuallyHidden';
import { CorrectionDialog } from './CorrectionDialog';
import { TABLE_COLUMNS, formatScore, isTitleOnly } from './enrichmentFormat';

interface LowConfidenceTableProps {
  /** Category slug to filter by; `undefined` lists every category. */
  category: string | undefined;
  /** Display name of the selected category, for the empty state. */
  categoryName: string | null;
}

type Notice = { kind: 'success' | 'error'; text: string };

const NUMBER_SX = { fontVariantNumeric: 'tabular-nums' } as const;

/**
 * Labels the model scored below the threshold, least sure first, with the two
 * fixes inline: Correct (set the labels by hand and lock them) and Re-label
 * (send the job back to the labeller).
 *
 * Owns its paging. The parent keys it by category, so changing the filter
 * remounts it on page 1 instead of showing an arbitrary slice of a new list.
 */
export function LowConfidenceTable({ category, categoryName }: LowConfidenceTableProps) {
  const [page, setPage] = useState(0);
  const [rowsPerPage, setRowsPerPage] = useState(25);
  const [correcting, setCorrecting] = useState<EnrichmentLowConfidenceRow | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);

  const { data, isLoading, error, refetch } = useListEnrichmentLowConfidenceQuery({
    limit: rowsPerPage,
    offset: page * rowsPerPage,
    category,
  });
  const [reenrich, { isLoading: reenriching }] = useReenrichEnrichmentJobMutation();

  const handleRelabel = async (row: EnrichmentLowConfidenceRow) => {
    try {
      await reenrich({ sourceId: row.sourceId, jobListingId: row.jobListingId }).unwrap();
      setNotice({
        kind: 'success',
        text: `Sent “${row.title ?? row.jobListingId}” back to the labeller. It runs every few minutes.`,
      });
    } catch (e) {
      setNotice({ kind: 'error', text: extractErrorMessage(e, 'Failed to re-label this job') });
    }
  };

  if (error) {
    return (
      <ErrorState
        inline
        message={extractErrorMessage(error, 'Failed to load low-confidence labels')}
        onRetry={() => refetch()}
      />
    );
  }

  if (isLoading || !data) {
    return (
      <SkeletonRegion label="Loading low-confidence labels…">
        <TableSkeleton columns={TABLE_COLUMNS} rows={8} surface="none" pagination />
      </SkeletonRegion>
    );
  }

  const lastPage = Math.max(0, Math.ceil(data.total / rowsPerPage) - 1);
  if (page > lastPage) {
    setPage(lastPage);
  }

  const threshold = formatScore(data.threshold, 1);

  return (
    <Box>
      {data.total === 0 ? (
        <Typography color="text.secondary" sx={{ py: 4 }}>
          No labels below {threshold}
          {categoryName ? ` in ${categoryName}` : ''}.
        </Typography>
      ) : (
        <>
          <Box sx={TABLE_SCROLL_SX}>
            <Table size="small" aria-label="Labels below the confidence threshold">
              <TableHead>
                <TableRow>
                  <TableCell>Job</TableCell>
                  <TableCell align="right">Score</TableCell>
                  <TableCell>Labels</TableCell>
                  <TableCell align="right">
                    <Box component="span" sx={VISUALLY_HIDDEN_SX}>
                      Actions
                    </Box>
                  </TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {data.rows.map((row) => (
                  <TableRow key={`${row.sourceId}:${row.jobListingId}`} hover>
                    <TableCell sx={{ minWidth: 200 }}>
                      {row.url ? (
                        <Link
                          href={row.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          color="inherit"
                          underline="hover"
                        >
                          {row.title ?? row.jobListingId}
                        </Link>
                      ) : (
                        (row.title ?? row.jobListingId)
                      )}
                      <Typography variant="body2" color="text.secondary">
                        {row.company}
                        {isTitleOnly(row) && ', no description (labelled from the title)'}
                      </Typography>
                    </TableCell>
                    <TableCell align="right" sx={{ ...NUMBER_SX, fontWeight: 600 }}>
                      {row.classifyConfidence != null ? formatScore(row.classifyConfidence) : '—'}
                    </TableCell>
                    <TableCell>
                      {/* Category over level: the one the model doubted is the
                          bold line, so the reason for the row reads at a glance. */}
                      <Facet
                        slug={row.category}
                        p={row.categoryConfidence}
                        threshold={data.threshold}
                      />
                      <Facet slug={row.level} p={row.levelConfidence} threshold={data.threshold} />
                    </TableCell>
                    <TableCell align="right" sx={{ whiteSpace: 'nowrap', verticalAlign: 'top' }}>
                      <Button size="small" onClick={() => setCorrecting(row)}>
                        Correct
                      </Button>
                      <Button
                        size="small"
                        color="inherit"
                        sx={{ color: 'text.secondary' }}
                        disabled={reenriching}
                        onClick={() => void handleRelabel(row)}
                      >
                        Re-label
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Box>
          <TablePagination
            component="div"
            count={data.total}
            page={page}
            onPageChange={(_e, next) => setPage(next)}
            rowsPerPage={rowsPerPage}
            onRowsPerPageChange={(e) => {
              setRowsPerPage(parseInt(e.target.value, 10));
              setPage(0);
            }}
            rowsPerPageOptions={[25, 50, 100]}
          />
        </>
      )}

      <CorrectionDialog
        open={correcting !== null}
        row={correcting}
        onClose={() => setCorrecting(null)}
      />

      <Snackbar
        open={notice !== null}
        autoHideDuration={notice?.kind === 'error' ? null : 5000}
        onClose={(_e, reason) => {
          if (reason !== 'clickaway') setNotice(null);
        }}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'left' }}
      >
        {notice ? (
          <Alert
            severity={notice.kind}
            variant="filled"
            onClose={() => setNotice(null)}
            sx={{ width: '100%' }}
          >
            {notice.text}
          </Alert>
        ) : undefined}
      </Snackbar>
    </Box>
  );
}

/**
 * A label with the model's probability for it. The part it doubted (below the
 * threshold) is set in black and bold; the part it was sure of stays grey, so
 * the reason a row is on this list reads at a glance.
 */
function Facet({
  slug,
  p,
  threshold,
}: {
  slug: string | null;
  p: number | null;
  threshold: number;
}) {
  if (!slug) return <Typography color="text.secondary">—</Typography>;
  const doubted = p != null && p < threshold;
  return (
    <Box sx={{ display: 'flex', alignItems: 'baseline', gap: 1, whiteSpace: 'nowrap' }}>
      <Typography
        variant="body2"
        component="span"
        sx={{ color: doubted ? 'text.primary' : 'text.secondary', fontWeight: doubted ? 600 : 400 }}
      >
        {FACET_LABELS[slug] ?? slug}
      </Typography>
      {p != null && (
        <Typography
          variant="body2"
          component="span"
          sx={{
            ...NUMBER_SX,
            color: doubted ? 'text.primary' : 'text.secondary',
            fontWeight: doubted ? 600 : 400,
          }}
        >
          {formatScore(p)}
        </Typography>
      )}
    </Box>
  );
}
