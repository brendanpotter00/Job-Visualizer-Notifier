import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { LoadingSkeletons } from '../../../../components/recent-jobs-page/RecentJobsList/LoadingSkeletons';

describe('LoadingSkeletons', () => {
  it('renders correct number of skeleton cards', () => {
    const { container } = render(<LoadingSkeletons count={3} />);

    // Count the number of Card components (they have class MuiCard-root)
    const cards = container.querySelectorAll('.MuiCard-root');
    expect(cards.length).toBe(3);
  });

  it('renders with many skeleton cards', () => {
    const { container } = render(<LoadingSkeletons count={10} />);

    const cards = container.querySelectorAll('.MuiCard-root');
    expect(cards.length).toBe(10);
  });

  it('has correct accessibility attributes', () => {
    render(<LoadingSkeletons count={3} />);

    const statusElement = screen.getByRole('status');
    expect(statusElement).toHaveAttribute('aria-label', 'Loading more jobs');
  });

  it.each([
    [false, true],
    [true, false],
  ])('reduced motion %s: pulse animation %s', (reduce, pulses) => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn().mockImplementation((query: string) => ({
        matches: reduce && query === '(prefers-reduced-motion: reduce)',
        media: query,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      }))
    );
    try {
      const { container } = render(<LoadingSkeletons count={1} />);
      for (const bone of container.querySelectorAll('.MuiSkeleton-root')) {
        expect(bone.classList.contains('MuiSkeleton-pulse')).toBe(pulses);
      }
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('all cards are marked aria-hidden', () => {
    const { container } = render(<LoadingSkeletons count={3} />);

    const cards = container.querySelectorAll('.MuiCard-root');
    cards.forEach((card) => {
      expect(card).toHaveAttribute('aria-hidden', 'true');
    });
  });
});
