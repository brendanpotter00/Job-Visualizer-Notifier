import { useState } from 'react';
import Box from '@mui/material/Box';
import Button from '@mui/material/Button';
import Container from '@mui/material/Container';
import FormControlLabel from '@mui/material/FormControlLabel';
import MenuItem from '@mui/material/MenuItem';
import Skeleton from '@mui/material/Skeleton';
import Switch from '@mui/material/Switch';
import TextField from '@mui/material/TextField';
import Typography from '@mui/material/Typography';
import RefreshIcon from '@mui/icons-material/Refresh';
import { adminApi, useGetEnrichmentSummaryQuery } from '../../features/admin/adminApi';
import { useAppDispatch } from '../../app/hooks';
import {
  PageHeaderSkeleton,
  SkeletonRegion,
  TableSkeleton,
} from '../../components/shared/Skeletons';
import { ErrorState } from '../../components/shared/ErrorDisplay';
import { extractErrorMessage } from '../../lib/errors';
import { RESPONSIVE } from '../../config/responsive';
import { useIsMobile } from '../../hooks/useIsMobile';
import { CategoryLedger } from './components/CategoryLedger';
import { LabelledJobsTable } from './components/LabelledJobsTable';
import {
  DEFAULT_SORT,
  SORT_OPTIONS,
  TABLE_COLUMNS,
  formatScore,
  sortPhrase,
  sortValue,
  type JobSort,
} from './components/enrichmentFormat';
import {
  ALL_SELECTED,
  selectionCounts,
  selectionName,
  type LedgerSelection,
} from './components/ledgerSelection';

const PAGE_TITLE = 'Admin · Enrichment';
const PAGE_SUBTITLE =
  'How many open jobs the labeller has labelled, and the labels it was least sure about.';

/**
 * Enrichment oversight. Labelling runs on the backend (the `enrich_pending`
 * task), so this page answers two questions only: how much is labelled, and
 * which labels deserve a second look. The category breakdown doubles as the
 * list's filter, down to a category's subcategories.
 */
export function AdminEnrichmentPage() {
  const dispatch = useAppDispatch();
  const isMobile = useIsMobile();
  const [selection, setSelection] = useState<LedgerSelection>(ALL_SELECTED);
  const [lowOnly, setLowOnly] = useState(false);
  const [sort, setSort] = useState<JobSort>(DEFAULT_SORT);
  const [rowsPerPage, setRowsPerPage] = useState(25);
  const summaryQuery = useGetEnrichmentSummaryQuery();
  const summary = summaryQuery.data;

  const handleRefresh = () => {
    // Tags, not refetch(): the list owns its query and whatever page it is on.
    dispatch(adminApi.util.invalidateTags(['EnrichmentSummary', 'EnrichmentJobs']));
  };

  const threshold = summary ? formatScore(summary.threshold, 1) : null;
  const counts = summary ? selectionCounts(summary, selection) : null;
  const shown = counts ? (lowOnly ? counts.lowConfidence : counts.labelled) : null;
  const phrase = sortPhrase(sort);
  // e.g. "1,266 below 0.7 in Business Ops, least sure first."
  const summaryLine =
    shown != null
      ? `${shown.toLocaleString()}${lowOnly ? ` below ${threshold}` : ''} in ${selectionName(selection)}, ${phrase}.`
      : `${phrase.charAt(0).toUpperCase()}${phrase.slice(1)}.`;

  // First load: one skeleton for the whole page. Headings arrive with the data,
  // so "the heading is there" keeps meaning "the page loaded" (see AGENTS.md).
  if (summaryQuery.isLoading && !summary) {
    return (
      <Container maxWidth="lg" sx={{ py: RESPONSIVE.spacing.pageMarginY }}>
        <SkeletonRegion label="Loading enrichment…">
          <PageHeaderSkeleton title={PAGE_TITLE} subtitle={PAGE_SUBTITLE} actions={1} />
          <SummarySkeleton />
          <TableSkeleton
            columns={TABLE_COLUMNS}
            rows={8}
            surface="none"
            pagination
            mobileVariant="list"
          />
        </SkeletonRegion>
      </Container>
    );
  }

  return (
    <Container maxWidth="lg" sx={{ py: RESPONSIVE.spacing.pageMarginY }}>
      <Box
        sx={{
          display: 'flex',
          alignItems: 'flex-start',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 2,
          mb: { xs: 3, sm: 5 },
        }}
      >
        <Box sx={{ flex: '1 1 320px', minWidth: 0 }}>
          <Typography variant="h4" component="h1" gutterBottom>
            {PAGE_TITLE}
          </Typography>
          <Typography variant="body2" color="text.secondary">
            {PAGE_SUBTITLE}
          </Typography>
        </Box>
        <Button variant="outlined" startIcon={<RefreshIcon />} onClick={handleRefresh}>
          Refresh
        </Button>
      </Box>

      {summaryQuery.error ? (
        <Box sx={{ mb: RESPONSIVE.spacing.sectionMarginB }}>
          <ErrorState
            inline
            message={extractErrorMessage(summaryQuery.error, 'Failed to load the label counts')}
            onRetry={() => summaryQuery.refetch()}
          />
        </Box>
      ) : summary ? (
        <Box component="section" aria-labelledby="enrichment-count" sx={{ mb: { xs: 4, sm: 6 } }}>
          <Box sx={{ mb: { xs: 3, sm: 4 } }}>
            <Typography
              id="enrichment-count"
              component="p"
              sx={{
                fontSize: { xs: '3rem', sm: '4.5rem' },
                fontWeight: 500,
                lineHeight: 1,
                letterSpacing: '-0.035em',
                fontVariantNumeric: 'tabular-nums',
                mb: 1,
              }}
            >
              {summary.labelled.toLocaleString()}
            </Typography>
            <Typography variant="body1" color="text.secondary">
              of {summary.openTotal.toLocaleString()} open jobs are labelled by the current model.
            </Typography>
          </Box>
          <CategoryLedger summary={summary} selected={selection} onSelect={setSelection} />
        </Box>
      ) : null}

      <Box component="section" aria-labelledby="labelled-jobs-heading">
        <Box
          sx={{
            display: 'flex',
            alignItems: 'flex-start',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            columnGap: 2,
            rowGap: 1,
            mb: 2,
          }}
        >
          <Box sx={{ minWidth: 0 }}>
            <Typography id="labelled-jobs-heading" variant="h6" component="h2">
              Labelled jobs
            </Typography>
            <Typography variant="body2" color="text.secondary">
              {summaryLine}
            </Typography>
          </Box>
          <Box
            sx={{
              display: 'flex',
              alignItems: 'center',
              flexWrap: 'wrap',
              columnGap: 2,
              rowGap: 1,
            }}
          >
            <FormControlLabel
              control={<Switch checked={lowOnly} onChange={(e) => setLowOnly(e.target.checked)} />}
              label={threshold ? `Below ${threshold} only` : 'Low confidence only'}
              sx={{ mr: 0 }}
            />
            {/* The table sorts from its headers; a phone has no headers. */}
            {isMobile && (
              <TextField
                select
                size="small"
                label="Sort"
                value={sortValue(sort)}
                onChange={(e) => {
                  const option = SORT_OPTIONS.find((o) => o.value === e.target.value);
                  if (option) setSort(option.sort);
                }}
              >
                {SORT_OPTIONS.map((option) => (
                  <MenuItem key={option.value} value={option.value}>
                    {option.label}
                  </MenuItem>
                ))}
              </TextField>
            )}
          </Box>
        </Box>
        <LabelledJobsTable
          selection={selection}
          lowOnly={lowOnly}
          sort={sort}
          onSortChange={setSort}
          rowsPerPage={rowsPerPage}
          onRowsPerPageChange={setRowsPerPage}
        />
      </Box>
    </Container>
  );
}

function SummarySkeleton() {
  return (
    <Box sx={{ mb: { xs: 4, sm: 6 } }}>
      <Skeleton variant="text" sx={{ fontSize: { xs: '3rem', sm: '4.5rem' }, width: 220 }} />
      <Skeleton variant="text" sx={{ width: 320, mb: 3 }} />
      {[0, 1, 2, 3, 4, 5, 6].map((i) => (
        <Skeleton key={i} variant="rectangular" height={44} sx={{ mb: 0.5 }} />
      ))}
    </Box>
  );
}
