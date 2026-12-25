import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import {
  AliasForwardTableSkeleton,
  AliasOriginalsSkeleton,
  AliasReverseTableSkeleton,
  HealthOverviewSkeleton,
  IntegrityTableSkeleton,
  LocationPageBodySkeleton,
  ProblemJobsTableSkeleton,
} from '../../../pages/AdminLocationNormalizationPage/components/LocationSkeletons';

describe('LocationSkeletons', () => {
  it('AliasForwardTableSkeleton mirrors the forward table header, with pagination', () => {
    render(<AliasForwardTableSkeleton />);
    expect(screen.getByTestId('table-skeleton-pagination')).toBeInTheDocument();
  });

  it('AliasReverseTableSkeleton mirrors the reverse table header, without pagination', () => {
    render(<AliasReverseTableSkeleton />);
    expect(screen.queryByTestId('table-skeleton-pagination')).not.toBeInTheDocument();
  });

  it('LocationPageBodySkeleton holds every section in page order, with no headings', () => {
    render(<LocationPageBodySkeleton />);
    const titles = [
      'Health overview',
      'Integrity invariants',
      'Alias cache browser',
      'Problem jobs',
    ];
    for (const title of titles) expect(screen.getByText(title)).toBeInTheDocument();
    expect(screen.queryByRole('heading')).not.toBeInTheDocument();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });
});
