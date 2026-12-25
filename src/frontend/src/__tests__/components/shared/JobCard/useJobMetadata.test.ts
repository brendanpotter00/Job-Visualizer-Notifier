import { describe, it, expect, beforeEach, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import { useJobMetadata } from '../../../../components/shared/JobCard/useJobMetadata';

/**
 * Tests for useJobMetadata hook
 * Verifies date formatting and memoization behavior
 */
describe('useJobMetadata', () => {
  beforeEach(() => {
    // Mock current time for consistent test results
    vi.setSystemTime(new Date('2025-12-01T12:00:00Z'));
  });

  describe('Date Formatting', () => {
    it('should format date as "X minutes ago" for recent jobs', () => {
      const tenMinutesAgo = '2025-12-01T11:50:00Z';
      const { result } = renderHook(() => useJobMetadata(tenMinutesAgo));

      expect(result.current.postedAgo).toBe('10 minutes ago');
    });
  });

  describe('Memoization', () => {
    it('should return different values when createdAt changes', () => {
      const firstCreatedAt = '2025-12-01T10:00:00Z';
      const secondCreatedAt = '2025-12-01T11:00:00Z';

      const { result, rerender } = renderHook(({ createdAt }) => useJobMetadata(createdAt), {
        initialProps: { createdAt: firstCreatedAt },
      });

      const firstValue = result.current.postedAgo;

      rerender({ createdAt: secondCreatedAt });
      const secondValue = result.current.postedAgo;

      // Different input should produce different output
      expect(firstValue).not.toBe(secondValue);
      expect(firstValue).toBe('about 2 hours ago');
      expect(secondValue).toBe('about 1 hour ago');
    });
  });
});
