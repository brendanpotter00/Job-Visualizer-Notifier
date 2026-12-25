import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import {
  ChartSkeleton,
  LoadingIndicator,
  LoadingState,
} from '../../../components/shared/LoadingIndicator';

describe('LoadingIndicator', () => {
  describe('Default rendering', () => {
    it('renders a progressbar named "Loading" and no spinner', () => {
      const { container } = render(<LoadingIndicator />);
      expect(screen.getByRole('progressbar')).toHaveAccessibleName('Loading');
      expect(container.querySelector('svg')).toBeNull();
      expect(container.querySelector('.MuiCircularProgress-root')).toBeNull();
    });

    it('applies the default minHeight of 200 when neither minHeight nor fullPage is set', () => {
      const { container } = render(<LoadingIndicator />);
      const box = container.firstChild as HTMLElement;
      expect(box).toHaveStyle({ minHeight: '200px' });
    });
  });

  describe('caption prop', () => {
    it('waves the caption, with the trailing ellipsis dropped', () => {
      render(<LoadingIndicator caption="Loading jobs..." />);
      const progressbar = screen.getByRole('progressbar');
      expect(progressbar).toHaveAccessibleName('Loading jobs');
      expect(progressbar).toHaveTextContent(/^Loading jobs$/);
    });
  });

  describe('fullPage prop', () => {
    it('applies minHeight: 100vh when fullPage is true', () => {
      const { container } = render(<LoadingIndicator fullPage />);
      const box = container.firstChild as HTMLElement;
      expect(box).toHaveStyle({ minHeight: `${window.innerHeight}px` });
    });

    // The discriminated-union prop type forbids passing `minHeight` alongside
    // `fullPage: true`, so there is no runtime precedence case to cover here.
  });

  describe('minHeight prop', () => {
    it('accepts a string minHeight', () => {
      const { container } = render(<LoadingIndicator minHeight="50vh" />);
      const box = container.firstChild as HTMLElement;
      expect(box).toHaveStyle({ minHeight: `${window.innerHeight / 2}px` });
    });
  });

  describe('LoadingState alias', () => {
    it('is the same reference as LoadingIndicator (export-as rename)', () => {
      expect(LoadingState).toBe(LoadingIndicator);
    });
  });

  describe('ChartSkeleton', () => {
    it('defaults to the 400px desktop chart height', () => {
      render(<ChartSkeleton />);
      expect(screen.getByTestId('chart-skeleton')).toHaveStyle({ height: '400px' });
    });

    it('accepts an explicit height', () => {
      render(<ChartSkeleton height={210} />);
      expect(screen.getByTestId('chart-skeleton')).toHaveStyle({ height: '210px' });
    });
  });
});
