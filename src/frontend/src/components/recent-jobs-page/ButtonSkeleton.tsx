import type { ReactElement } from 'react';
import Skeleton from '@mui/material/Skeleton';
import { useSkeletonAnimation } from '../../hooks/useSkeletonAnimation';

/**
 * While `loading`, draws a rounded skeleton the exact size of `children` (MUI's
 * Skeleton sizes itself from its child and hides it), so a button that is still
 * working out its label holds its space visibly instead of as a blank gap.
 * Otherwise renders `children` as is.
 *
 * A component, not a hook, so the buttons that use it can keep their early
 * returns.
 */
export function ButtonSkeleton({
  loading,
  children,
}: {
  loading: boolean;
  children: ReactElement;
}) {
  const animation = useSkeletonAnimation();
  if (!loading) return children;
  return (
    <Skeleton variant="rounded" animation={animation} data-testid="button-skeleton">
      {children}
    </Skeleton>
  );
}
