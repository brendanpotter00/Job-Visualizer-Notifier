import { Box, Card, CardContent, Skeleton, Stack, Typography } from '@mui/material';
import { RESPONSIVE } from '../../../config/responsive';
import { useSkeletonAnimation } from '../../../hooks/useSkeletonAnimation';
import { SKELETON_CONTROL_HEIGHT } from '../../shared/Skeletons';
import { CARD_VARIANT } from '../../shared/JobCard/jobCardStyles';

export const LOADING_MORE_JOBS_LABEL = 'Loading more jobs';
export const LOADING_JOBS_LABEL = 'Loading jobs';

/** MUI's small chip height on desktop; `RESPONSIVE.jobCard.chipHeight` is the phone one. */
const DESKTOP_CHIP_HEIGHT = 24;
const CHIP_HEIGHT = { xs: RESPONSIVE.jobCard.chipHeight, sm: DESKTOP_CHIP_HEIGHT };
/** The Apply button: 36px on a phone, the theme's 44px floor on desktop. */
const APPLY_SX = {
  flexShrink: 0,
  width: 64,
  height: { xs: RESPONSIVE.jobCard.applyMinHeight, sm: SKELETON_CONTROL_HEIGHT },
  borderRadius: 2,
};
const LOGO_SX = {
  flexShrink: 0,
  width: { xs: RESPONSIVE.logoSize.compact, sm: RESPONSIVE.logoSize.default },
  height: { xs: RESPONSIVE.logoSize.compact, sm: RESPONSIVE.logoSize.default },
};

interface LoadingSkeletonsProps {
  /** Number of skeleton cards to render. */
  count: number;
  /** What the status region announces; the first page reads "Loading jobs". */
  label?: string;
}

/**
 * Placeholder job cards, shaped like `JobListingCard` (shared/JobCard): the
 * logo tile beside the company name and title, the Apply button top right, a
 * location chip row, a category/level chip row and the "Posted …" line, with
 * the card's own padding, gaps and phone sizes. So the first page of jobs
 * swaps in without the list changing shape.
 *
 * The optional "DM the hiring team" link is left out: most cards have none.
 */
export function LoadingSkeletons({
  count,
  label = LOADING_MORE_JOBS_LABEL,
}: LoadingSkeletonsProps) {
  const animation = useSkeletonAnimation();
  return (
    <div role="status" aria-label={label}>
      {Array.from({ length: count }).map((_, index) => (
        <Card
          key={`skeleton-${index}`}
          variant={CARD_VARIANT}
          sx={{ mb: RESPONSIVE.spacing.cardMarginB }}
          aria-hidden="true"
          data-testid="job-card-skeleton"
        >
          <CardContent
            sx={{
              p: RESPONSIVE.spacing.cardPadding,
              '&:last-child': { pb: RESPONSIVE.spacing.cardPaddingBottom },
            }}
          >
            <Stack spacing={RESPONSIVE.spacing.cardStackSpacing}>
              {/* Header: logo + company name + title, Apply on the right */}
              <Stack direction="row" spacing={1.5} alignItems="flex-start">
                <Stack
                  direction="row"
                  spacing={1.5}
                  alignItems="center"
                  sx={{ flex: 1, minWidth: 0 }}
                >
                  <Skeleton variant="rounded" animation={animation} sx={LOGO_SX} />
                  <Box sx={{ flex: 1, minWidth: 0 }}>
                    <Typography variant="subtitle2" component="div">
                      <Skeleton animation={animation} width="20%" sx={{ minWidth: 64 }} />
                    </Typography>
                    <Typography
                      variant="h6"
                      component="div"
                      sx={{ fontSize: RESPONSIVE.fontSize.cardTitle }}
                    >
                      <Skeleton animation={animation} width="55%" />
                    </Typography>
                  </Box>
                </Stack>
                <Skeleton variant="rounded" animation={animation} sx={APPLY_SX} />
              </Stack>

              {/* Location chips */}
              <Stack direction="row" spacing={1}>
                <Skeleton
                  variant="rounded"
                  animation={animation}
                  sx={{ width: 96, height: CHIP_HEIGHT }}
                />
              </Stack>

              {/* Category + level chips */}
              <Stack direction="row" spacing={1}>
                <Skeleton
                  variant="rounded"
                  animation={animation}
                  sx={{ width: 140, height: CHIP_HEIGHT }}
                />
                <Skeleton
                  variant="rounded"
                  animation={animation}
                  sx={{ width: 56, height: CHIP_HEIGHT }}
                />
              </Stack>

              {/* Posted date */}
              <Typography variant="caption" component="div">
                <Skeleton animation={animation} width={140} />
              </Typography>
            </Stack>
          </CardContent>
        </Card>
      ))}
    </div>
  );
}
