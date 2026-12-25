import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { AppFooter } from '../../../components/layout/AppFooter.tsx';

describe('AppFooter', () => {
  describe('Rendering', () => {
    it('renders footer with semantic footer element', () => {
      const { container } = render(<AppFooter />);
      const footer = container.querySelector('footer');
      expect(footer).toBeInTheDocument();
    });

    it('renders link to LinkedIn profile', () => {
      render(<AppFooter />);
      const link = screen.getByRole('link', { name: 'Brendan Potter' });
      expect(link).toBeInTheDocument();
    });
  });

  describe('Link Behavior', () => {
    it('link opens in new tab', () => {
      render(<AppFooter />);
      const link = screen.getByRole('link', { name: 'Brendan Potter' });
      expect(link).toHaveAttribute('target', '_blank');
    });

    it('link has security attributes', () => {
      render(<AppFooter />);
      const link = screen.getByRole('link', { name: 'Brendan Potter' });
      expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    });
  });
});
