import { useState, type ReactNode } from 'react';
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
import TableSortLabel from '@mui/material/TableSortLabel';
import Typography from '@mui/material/Typography';
import {
  useListEnrichmentJobsQuery,
  useReenrichEnrichmentJobMutation,
  type EnrichmentJobRow,
  type EnrichmentJobSortKey,
} from '../../../features/admin/adminApi';
import { SkeletonRegion, TableSkeleton } from '../../../components/shared/Skeletons';
import { ErrorState } from '../../../components/shared/ErrorDisplay';
import { extractErrorMessage } from '../../../lib/errors';
import { TABLE_SCROLL_SX } from '../../../config/responsive';
import { useIsMobile } from '../../../hooks/useIsMobile';
import { VISUALLY_HIDDEN_SX } from '../../../lib/visuallyHidden';
import { CorrectionDialog } from './CorrectionDialog';
import {
  FIRST_DIRECTION,
  TABLE_COLUMNS,
  formatPosted,
  formatScore,
  isTitleOnly,
  type JobSort,
} from './enrichmentFormat';
import {
  facetLabel,
  selectionArgs,
  selectionKey,
  selectionName,
  type LedgerSelection,
} from './ledgerSelection';

interface LabelledJobsTableProps {
  selection: LedgerSelection;
  /** Only the labels scored below the threshold. */
  lowOnly: boolean;
  sort: JobSort;
  onSortChange: (sort: JobSort) => void;
  rowsPerPage: number;
  onRowsPerPageChange: (rowsPerPage: number) => void;
}

type Notice = { kind: 'success' | 'error'; text: string };

const NUMBER_SX = { fontVariantNumeric: 'tabular-nums' } as const;

/**
 * The labelled jobs in the ledger's selection, with the two fixes inline:
 * Correct (set the labels by hand and lock them) and Re-label (send the job
 * back to the labeller). A table from `sm` up, sortable by its headers; a
 * stacked list on a phone, sorted from the page's sort menu.
 *
 * Owns only its page, which goes back to 1 whenever the selection, switch,
 * sort or page size changes, instead of showing an arbitrary slice of a new
 * list. That is derived from a key rather than done by remounting: a remount
 * starts a fresh query, so every header click would flash the skeleton. This
 * way the last rows stay up, dimmed, until the new ones land.
 */
export function LabelledJobsTable({
  selection,
  lowOnly,
  sort,
  onSortChange,
  rowsPerPage,
  onRowsPerPageChange,
}: LabelledJobsTableProps) {
  const isMobile = useIsMobile();
  // The page belongs to one view of the list. A page stored under another
  // view's key reads as page 1 (adjusting state from props, no effect).
  const viewKey = [selectionKey(selection), lowOnly, sort.key, sort.dir, rowsPerPage].join('|');
  const [paging, setPaging] = useState({ viewKey, page: 0 });
  const page = paging.viewKey === viewKey ? paging.page : 0;
  const setPage = (next: number) => setPaging({ viewKey, page: next });
  const [correcting, setCorrecting] = useState<EnrichmentJobRow | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);

  const { data, isLoading, isFetching, error, refetch } = useListEnrichmentJobsQuery({
    limit: rowsPerPage,
    offset: page * rowsPerPage,
    ...selectionArgs(selection),
    lowOnly,
    sort: sort.key,
    dir: sort.dir,
  });
  const [reenrich, { isLoading: reenriching }] = useReenrichEnrichmentJobMutation();

  const handleRelabel = async (row: EnrichmentJobRow) => {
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
        message={extractErrorMessage(error, 'Failed to load labelled jobs')}
        onRetry={() => refetch()}
      />
    );
  }

  if (isLoading || !data) {
    return (
      <SkeletonRegion label="Loading labelled jobs…">
        <TableSkeleton
          columns={TABLE_COLUMNS}
          rows={8}
          surface="none"
          pagination
          mobileVariant="list"
        />
      </SkeletonRegion>
    );
  }

  // Fixing the last row of the last page empties that page: step back.
  const lastPage = Math.max(0, Math.ceil(data.total / rowsPerPage) - 1);
  if (page > lastPage) {
    setPage(lastPage);
  }

  const threshold = formatScore(data.threshold, 1);
  const actions = (row: EnrichmentJobRow) => (
    <>
      <Button size="small" onClick={() => setCorrecting(row)} sx={{ whiteSpace: 'nowrap' }}>
        Correct
      </Button>
      <Button
        size="small"
        color="inherit"
        sx={{ color: 'text.secondary', whiteSpace: 'nowrap' }}
        disabled={reenriching}
        onClick={() => void handleRelabel(row)}
      >
        Re-label
      </Button>
    </>
  );

  return (
    <Box>
      {/* While a new view loads, the last one stays on screen, dimmed. */}
      <Box aria-busy={isFetching} sx={{ opacity: isFetching ? 0.5 : 1 }}>
        {data.total === 0 ? (
          <Typography color="text.secondary" sx={{ py: 4 }}>
            {lowOnly ? `No labels below ${threshold}` : 'No labelled jobs'}
            {selection.kind === 'all' ? '' : ` in ${selectionName(selection)}`}.
          </Typography>
        ) : (
          <>
            {isMobile ? (
              <JobList rows={data.rows} threshold={data.threshold} actions={actions} />
            ) : (
              <JobTable
                rows={data.rows}
                threshold={data.threshold}
                actions={actions}
                sort={sort}
                onSortChange={onSortChange}
              />
            )}
            <TablePagination
              component="div"
              count={data.total}
              page={page}
              onPageChange={(_e, next) => setPage(next)}
              rowsPerPage={rowsPerPage}
              onRowsPerPageChange={(e) => onRowsPerPageChange(parseInt(e.target.value, 10))}
              // A phone gets no page-size picker: on a 320px screen it pushed
              // the next-page button out of reach.
              rowsPerPageOptions={isMobile ? [] : [25, 50, 100]}
            />
          </>
        )}
      </Box>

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

interface RowsProps {
  rows: EnrichmentJobRow[];
  threshold: number;
  actions: (row: EnrichmentJobRow) => ReactNode;
}

function rowKey(row: EnrichmentJobRow): string {
  return `${row.sourceId}:${row.jobListingId}`;
}

/**
 * Six columns fit a narrow desktop (the drawer open beside ~670px of table)
 * only with slightly tighter cells; from `lg` up this restates MUI's small
 * cell padding (16px a side), so a wide screen looks as before.
 */
const CELL_PADDING_SX = { '& .MuiTableCell-root': { px: { xs: 1.5, lg: 2 } } } as const;

/**
 * On a wide screen labels, dates and the two actions hold one line and only
 * the job title wraps (the table as it always looked). Below `lg` they may
 * wrap too, so the table fits instead of pushing the actions out of reach.
 */
const ONE_LINE_WHEN_WIDE = { whiteSpace: { xs: 'normal', lg: 'nowrap' } } as const;

/** The sortable columns, in table order, with their header text. */
const SORTABLE: readonly { key: EnrichmentJobSortKey; label: string; align: 'left' | 'right' }[] = [
  { key: 'score', label: 'Score', align: 'right' },
  { key: 'subcategory', label: 'Subcategory', align: 'left' },
  { key: 'posted', label: 'Posted', align: 'left' },
];

function JobTable({
  rows,
  threshold,
  actions,
  sort,
  onSortChange,
}: RowsProps & { sort: JobSort; onSortChange: (sort: JobSort) => void }) {
  const header = (key: EnrichmentJobSortKey) => {
    const column = SORTABLE.find((c) => c.key === key)!;
    const active = sort.key === key;
    return (
      <TableCell align={column.align} sortDirection={active ? sort.dir : false}>
        <TableSortLabel
          active={active}
          direction={active ? sort.dir : FIRST_DIRECTION[key]}
          onClick={() =>
            onSortChange(
              active
                ? { key, dir: sort.dir === 'asc' ? 'desc' : 'asc' }
                : { key, dir: FIRST_DIRECTION[key] }
            )
          }
        >
          {column.label}
        </TableSortLabel>
      </TableCell>
    );
  };

  return (
    <Box sx={TABLE_SCROLL_SX}>
      <Table size="small" aria-label="Labelled jobs" sx={CELL_PADDING_SX}>
        <TableHead>
          <TableRow>
            {/* A share, not a floor: the title column gives way on a narrow
                table rather than pushing the actions out of reach. */}
            <TableCell sx={{ width: '28%' }}>Job</TableCell>
            {header('score')}
            <TableCell>Labels</TableCell>
            {header('subcategory')}
            {header('posted')}
            <TableCell align="right">
              <Box component="span" sx={VISUALLY_HIDDEN_SX}>
                Actions
              </Box>
            </TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {rows.map((row) => (
            <TableRow key={rowKey(row)} hover>
              <TableCell>
                <JobTitle row={row} />
                <Typography variant="body2" color="text.secondary">
                  <CompanyNotes row={row} />
                </Typography>
              </TableCell>
              <TableCell align="right" sx={{ ...NUMBER_SX, fontWeight: 600 }}>
                {row.classifyConfidence != null ? formatScore(row.classifyConfidence) : '—'}
              </TableCell>
              <TableCell>
                {/* Category over level: the one the model doubted is the
                    bold line, so the reason for the row reads at a glance. */}
                <Facet slug={row.category} p={row.categoryConfidence} threshold={threshold} />
                <Facet slug={row.level} p={row.levelConfidence} threshold={threshold} />
              </TableCell>
              <TableCell>
                <Facet
                  slug={row.shownSubcategory}
                  p={row.shownSubcategoryConfidence}
                  threshold={threshold}
                />
              </TableCell>
              <TableCell sx={{ ...NUMBER_SX, ...ONE_LINE_WHEN_WIDE }}>
                {formatPosted(row.firstSeenAt)}
              </TableCell>
              <TableCell align="right" sx={{ verticalAlign: 'top' }}>
                {/* Side by side when there is room; Re-label drops under
                    Correct on a narrow table instead of pushing it wider. */}
                <Box
                  sx={{
                    display: 'flex',
                    flexWrap: { xs: 'wrap', lg: 'nowrap' },
                    justifyContent: 'flex-end',
                  }}
                >
                  {actions(row)}
                </Box>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Box>
  );
}

/**
 * The phone layout: one stacked entry per job, the same facts as a table row
 * in reading order, the two fixes under them.
 */
function JobList({ rows, threshold, actions }: RowsProps) {
  return (
    <Box component="ul" aria-label="Labelled jobs" sx={{ listStyle: 'none', m: 0, p: 0 }}>
      {rows.map((row) => (
        <Box
          component="li"
          key={rowKey(row)}
          sx={{ py: 1.5, borderTop: 1, borderColor: 'divider', minWidth: 0 }}
        >
          <Box sx={{ overflowWrap: 'anywhere' }}>
            <JobTitle row={row} />
          </Box>
          <Typography variant="body2" color="text.secondary" sx={{ overflowWrap: 'anywhere' }}>
            <CompanyNotes row={row} />
            {` · Posted ${formatPosted(row.firstSeenAt)}`}
          </Typography>
          <Box
            sx={{
              display: 'flex',
              flexWrap: 'wrap',
              columnGap: 2,
              rowGap: 0.25,
              mt: 0.75,
            }}
          >
            <Facet label="Score" p={row.classifyConfidence} threshold={threshold} />
            <Facet slug={row.category} p={row.categoryConfidence} threshold={threshold} />
            <Facet slug={row.level} p={row.levelConfidence} threshold={threshold} />
            {row.shownSubcategory && (
              <Facet
                slug={row.shownSubcategory}
                p={row.shownSubcategoryConfidence}
                threshold={threshold}
              />
            )}
          </Box>
          <Box sx={{ display: 'flex', gap: 1, mt: 0.75, ml: -0.75 }}>{actions(row)}</Box>
        </Box>
      ))}
    </Box>
  );
}

function JobTitle({ row }: { row: EnrichmentJobRow }) {
  const text = row.title ?? row.jobListingId;
  if (!row.url) return <>{text}</>;
  return (
    <Link
      href={row.url}
      target="_blank"
      rel="noopener noreferrer"
      color="inherit"
      underline="hover"
    >
      {text}
    </Link>
  );
}

/** The company, plus why the score may not be the model's own say. */
function CompanyNotes({ row }: { row: EnrichmentJobRow }) {
  return (
    <>
      {row.company}
      {isTitleOnly(row) && ', no description (labelled from the title)'}
      {row.humanCorrectedAt && ', corrected by hand'}
    </>
  );
}

/**
 * A label with the model's probability for it. The part it doubted (below the
 * threshold) is set in black and bold; the part it was sure of stays grey, so
 * the reason a row is on this list reads at a glance. `label` names a bare
 * number (the row score) instead of a slug.
 */
function Facet({
  slug,
  label,
  p,
  threshold,
}: {
  slug?: string | null;
  label?: string;
  p: number | null;
  threshold: number;
}) {
  const name = label ?? (slug ? facetLabel(slug) : null);
  if (!name) return <Typography color="text.secondary">—</Typography>;
  const doubted = p != null && p < threshold;
  const tone = {
    color: doubted ? 'text.primary' : 'text.secondary',
    fontWeight: doubted ? 600 : 400,
  } as const;
  return (
    // Below `lg` a long label may wrap; its number never leaves it.
    <Box sx={{ display: 'flex', alignItems: 'baseline', gap: 1 }}>
      <Typography
        variant="body2"
        component="span"
        sx={{ ...(label ? { color: 'text.secondary' } : tone), ...ONE_LINE_WHEN_WIDE }}
      >
        {name}
      </Typography>
      {p != null && (
        <Typography
          variant="body2"
          component="span"
          sx={{ ...NUMBER_SX, ...tone, whiteSpace: 'nowrap' }}
        >
          {formatScore(p)}
        </Typography>
      )}
    </Box>
  );
}
