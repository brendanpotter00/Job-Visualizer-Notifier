import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { EmptyJobListState } from '../../../components/shared/EmptyJobListState.tsx';
import { EMPTY_STATE_MESSAGES } from '../../../constants/messages.ts';

/**
 * Tests for EmptyJobListState component
 * Verifies empty state rendering with default and custom messages
 */
describe('EmptyJobListState', () => {
  describe('Default Rendering', () => {
    it('should render default title when no custom title provided', () => {
      render(<EmptyJobListState />);

      expect(screen.getByText(EMPTY_STATE_MESSAGES.NO_JOBS_TITLE)).toBeInTheDocument();
    });

    it('should render default message when no custom message provided', () => {
      render(<EmptyJobListState />);

      expect(screen.getByText(EMPTY_STATE_MESSAGES.NO_JOBS_HINT)).toBeInTheDocument();
    });
  });

  describe('Custom Props', () => {
    it('should render custom title when provided', () => {
      const customTitle = 'Custom Empty State Title';
      render(<EmptyJobListState title={customTitle} />);

      expect(screen.getByText(customTitle)).toBeInTheDocument();
      expect(screen.queryByText(EMPTY_STATE_MESSAGES.NO_JOBS_TITLE)).not.toBeInTheDocument();
    });

    it('should render custom message when provided', () => {
      const customMessage = 'This is a custom hint message';
      render(<EmptyJobListState message={customMessage} />);

      expect(screen.getByText(customMessage)).toBeInTheDocument();
      expect(screen.queryByText(EMPTY_STATE_MESSAGES.NO_JOBS_HINT)).not.toBeInTheDocument();
    });

    it('should not render message when empty string is provided', () => {
      render(<EmptyJobListState message="" />);

      expect(screen.getByText(EMPTY_STATE_MESSAGES.NO_JOBS_TITLE)).toBeInTheDocument();
      expect(screen.queryByText(EMPTY_STATE_MESSAGES.NO_JOBS_HINT)).not.toBeInTheDocument();
    });
  });

  describe('Typography Variants', () => {
    it('should render title as h6 variant', () => {
      render(<EmptyJobListState />);
      const title = screen.getByText(EMPTY_STATE_MESSAGES.NO_JOBS_TITLE);

      expect(title.tagName).toBe('H6');
    });
  });

});
