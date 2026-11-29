import { useState } from 'react';
import Box from '@mui/material/Box';
import Button from '@mui/material/Button';
import Container from '@mui/material/Container';
import Skeleton from '@mui/material/Skeleton';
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
import { FACET_LABELS } from '../../constants/enrichment';
import { CategoryLedger } from './components/CategoryLedger';
import { LowConfidenceTable } from './components/LowConfidenceTable';
import { TABLE_COLUMNS, formatScore } from './components/enrichmentFormat';

const PAGE_TITLE = 'Admin · Enrichment';
const PAGE_SUBTITLE =
  'How many open jobs the labeller has labelled, and the labels it was least sure about.';

/**
 * Enrichment oversight. Labelling runs on the backend (the `enrich_pending`
 * task), so this page answers two questions only: how much is labelled, and
 * which labels deserve a second look. The category breakdown doubles as the
 * list's filter.
 */
export function AdminEnrichmentPage() {
  const dispatch = useAppDispatch();
  const [category, setCategory] = useState<string | undefined>(undefined);
  const summaryQuery = useGetEnrichmentSummaryQuery();
  const summary = summaryQuery.data;

  const handleRefresh = () => {
    // Tags, not refetch(): the list owns its query and whatever page it is on.
    dispatch(adminApi.util.invalidateTags(['EnrichmentSummary', 'EnrichmentLowConfidence']));
  };

  const categoryName = category ? (FACET_LABELS[category] ?? category) : null;
  const selectedLow = summary
    ? category
      ? (summary.categories.find((c) => c.slug === category)?.lowConfidence ?? 0)
      : summary.lowConfidence
    : null;

  // First load: one skeleton for the whole page. Headings arrive with the data,
  // so "the heading is there" keeps meaning "the page loaded" (see AGENTS.md).
  if (summaryQuery.isLoading && !summary) {
    return (
      <Container maxWidth="lg" sx={{ py: RESPONSIVE.spacing.pageMarginY }}>
        <SkeletonRegion label="Loading enrichment…">
          <PageHeaderSkeleton title={PAGE_TITLE} subtitle={PAGE_SUBTITLE} actions={1} />
          <SummarySkeleton />
          <TableSkeleton columns={TABLE_COLUMNS} rows={8} surface="none" pagination />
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
          <CategoryLedger summary={summary} selected={category} onSelect={setCategory} />
        </Box>
      ) : null}

      <Box component="section" aria-labelledby="low-confidence-heading">
        <Typography id="low-confidence-heading" variant="h6" component="h2">
          {summary ? `Labels below ${formatScore(summary.threshold, 1)}` : 'Low-confidence labels'}
        </Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          {selectedLow != null
            ? `${selectedLow.toLocaleString()} in ${categoryName ?? 'all categories'}, least sure first.`
            : 'Least sure first.'}
        </Typography>
        <LowConfidenceTable
          key={category ?? 'all'}
          category={category}
          categoryName={categoryName}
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
