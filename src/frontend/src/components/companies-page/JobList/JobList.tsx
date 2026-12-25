import { Box, Typography, Stack } from '@mui/material';
import { JobListingCard } from '../../shared/JobCard/JobListingCard.tsx';
import { JobListSkeleton } from '../../shared/LoadingIndicator.tsx';
import { EmptyJobListState } from '../../shared/EmptyJobListState.tsx';
import { VirtualJobRows } from '../../recent-jobs-page/RecentJobsList/VirtualJobRows.tsx';
import { VIRTUAL_LIST_CONFIG } from '../../../constants/ui.ts';
import type { Job } from '../../../types';
import type { ApplyClickSurface } from '../../../features/auth/authService';

interface JobListProps {
  /** Jobs to display */
  jobs: Job[];

  /** Loading state */
  isLoading?: boolean;

  /** Where the list is rendered, logged with each apply click. */
  surface: ApplyClickSurface;

  /**
   * Set this where the list scrolls with the page. A list longer than
   * `VIRTUAL_LIST_CONFIG.VIRTUALIZE_ABOVE` then mounts only the cards near the viewport.
   * Leave it off inside a dialog: a dialog scrolls by itself, and `VirtualJobRows`
   * follows the window, so it would show the first cards and then nothing.
   */
  scrollsWithPage?: boolean;
}

/**
 * List component for displaying job postings
 */
export function JobList({
  jobs,
  isLoading = false,
  surface,
  scrollsWithPage = false,
}: JobListProps) {
  if (isLoading) {
    return <JobListSkeleton count={5} />;
  }

  if (jobs.length === 0) {
    return <EmptyJobListState />;
  }

  return (
    <Stack spacing={2}>
      <Typography variant="body2" color="text.secondary">
        {jobs.length} {jobs.length === 1 ? 'job' : 'jobs'} found
      </Typography>
      {scrollsWithPage && jobs.length > VIRTUAL_LIST_CONFIG.VIRTUALIZE_ABOVE ? (
        // The Stack spaces the short list by 16px; a card's own margin is 8px on phones.
        <Box sx={{ '& .MuiCard-root': { mb: 2 } }}>
          <VirtualJobRows jobs={jobs} totalCount={jobs.length} surface={surface} />
        </Box>
      ) : (
        jobs.map((job) => <JobListingCard key={job.id} job={job} surface={surface} />)
      )}
    </Stack>
  );
}
