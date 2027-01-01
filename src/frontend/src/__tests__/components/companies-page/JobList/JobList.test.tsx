import { describe, it, expect, beforeAll, afterAll } from 'vitest';
import { render, screen } from '@testing-library/react';
import { JobList } from '../../../../components/companies-page/JobList/JobList';
import { VIRTUAL_LIST_CONFIG } from '../../../../constants/ui';
import type { Job } from '../../../../types';

describe('JobList', () => {
  const mockJobs: Job[] = [
    {
      id: '1',
      source: 'backend-scraper',
      company: 'spacex',
      title: 'Frontend Engineer',
      createdAt: new Date().toISOString(),
      firstSeenAt: new Date().toISOString(),
      url: 'https://example.com/job/1',
      raw: {},
    },
    {
      id: '2',
      source: 'backend-scraper',
      company: 'spotify',
      title: 'Backend Engineer',
      createdAt: new Date().toISOString(),
      firstSeenAt: new Date().toISOString(),
      url: 'https://example.com/job/2',
      raw: {},
    },
  ];

  it('displays loading skeletons when loading', () => {
    const { container } = render(<JobList jobs={[]} isLoading={true} surface="company" />);
    // Check for skeleton elements (MUI Skeleton uses span with specific class)
    const skeletons = container.querySelectorAll('.MuiSkeleton-root');
    expect(skeletons.length).toBeGreaterThan(0);
  });

  it('displays empty state when no jobs', () => {
    render(<JobList jobs={[]} isLoading={false} surface="company" />);
    expect(screen.getByText(/no jobs found matching your filters/i)).toBeInTheDocument();
  });

  it('displays job count with correct pluralization for multiple jobs', () => {
    render(<JobList jobs={mockJobs} isLoading={false} surface="company" />);
    expect(screen.getByText('2 jobs found')).toBeInTheDocument();
  });

  it('displays job count with correct pluralization for single job', () => {
    render(<JobList jobs={[mockJobs[0]]} isLoading={false} surface="company" />);
    expect(screen.getByText('1 job found')).toBeInTheDocument();
  });

  it('renders all jobs', () => {
    render(<JobList jobs={mockJobs} isLoading={false} surface="company" />);
    expect(screen.getByText('Frontend Engineer')).toBeInTheDocument();
    expect(screen.getByText('Backend Engineer')).toBeInTheDocument();
  });

  it('does not show jobs when loading', () => {
    render(<JobList jobs={mockJobs} isLoading={true} surface="company" />);
    expect(screen.queryByText('Frontend Engineer')).not.toBeInTheDocument();
    expect(screen.queryByText('Backend Engineer')).not.toBeInTheDocument();
  });

  describe('long lists', () => {
    // jsdom does no layout, so every height is 0 and a virtual list would think
    // that all rows fit on screen. A fixed height makes the window math real.
    const CARD_HEIGHT = 200;
    let original: PropertyDescriptor | undefined;
    beforeAll(() => {
      original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight');
      Object.defineProperty(HTMLElement.prototype, 'offsetHeight', {
        configurable: true,
        get: () => CARD_HEIGHT,
      });
    });
    afterAll(() => {
      if (original) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', original);
      else Reflect.deleteProperty(HTMLElement.prototype, 'offsetHeight');
    });

    const longList = (count: number): Job[] =>
      Array.from({ length: count }, (_, i) => ({ ...mockJobs[0], id: `job-${i}` }));
    const cards = () => screen.getAllByRole('heading', { level: 3 }).length;

    it('mounts only the cards near the viewport, and still counts every job', () => {
      render(<JobList jobs={longList(3636)} surface="company" scrollsWithPage />);

      expect(screen.getByText('3636 jobs found')).toBeInTheDocument();
      expect(cards()).toBeGreaterThan(0);
      expect(cards()).toBeLessThanOrEqual(
        Math.ceil(window.innerHeight / CARD_HEIGHT) + 2 * VIRTUAL_LIST_CONFIG.OVERSCAN + 2
      );
      expect(screen.getAllByRole('listitem')[0]).toHaveAttribute('aria-setsize', '3636');
    });

    it('mounts every card up to VIRTUALIZE_ABOVE, so find-in-page still reaches them all', () => {
      render(
        <JobList
          jobs={longList(VIRTUAL_LIST_CONFIG.VIRTUALIZE_ABOVE)}
          surface="company"
          scrollsWithPage
        />
      );

      expect(cards()).toBe(VIRTUAL_LIST_CONFIG.VIRTUALIZE_ABOVE);
    });

    it('leaves the same 16px between cards as a short list, also on phones', () => {
      render(<JobList jobs={longList(100)} surface="company" scrollsWithPage />);

      const card = screen.getAllByRole('heading', { level: 3 })[0].closest('.MuiCard-root');
      expect(getComputedStyle(card as Element).marginBottom).toBe('16px');
    });

    it('mounts every card where the list does not scroll with the page (a dialog)', () => {
      render(<JobList jobs={longList(80)} surface="company_bucket" />);

      expect(cards()).toBe(80);
    });
  });
});
