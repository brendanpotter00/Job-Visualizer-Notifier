import { describe, it, expect } from 'vitest';
import {
  calculateSinceTimestamp,
  getTimeWindowDuration,
  getBucketSize,
  formatBucketLabel,
  roundToBucketStart,
  calculateJobDateRange,
  formatAge,
} from '../../lib/date';
import { TIME_WINDOW_DURATIONS, BUCKET_SIZES, TIME_UNITS } from '../../constants/time';
import type { TimeWindow, TimeBucket } from '../../types';

describe('dateUtils', () => {
  describe('getTimeWindowDuration', () => {
    it('should use constants from timeConstants module', () => {
      const allWindows: TimeWindow[] = [
        '30m',
        '1h',
        '3h',
        '6h',
        '12h',
        '24h',
        '3d',
        '7d',
        '14d',
        '30d',
        '90d',
        '180d',
      ];

      allWindows.forEach((window) => {
        expect(getTimeWindowDuration(window)).toBe(TIME_WINDOW_DURATIONS[window]);
      });
    });
  });

  describe('getBucketSize', () => {
    it('should return 5 minutes for 30m window', () => {
      expect(getBucketSize('30m')).toBe(5 * TIME_UNITS.MINUTE);
    });

    it('should return 1 hour for 6h window', () => {
      expect(getBucketSize('6h')).toBe(TIME_UNITS.HOUR);
    });

    it('should use constants from timeConstants module', () => {
      const allWindows: TimeWindow[] = [
        '30m',
        '1h',
        '3h',
        '6h',
        '12h',
        '24h',
        '3d',
        '7d',
        '14d',
        '30d',
        '90d',
        '180d',
      ];

      allWindows.forEach((window) => {
        expect(getBucketSize(window)).toBe(BUCKET_SIZES[window]);
      });
    });
  });

  describe('calculateSinceTimestamp', () => {
    it('should return ISO 8601 string', () => {
      const result = calculateSinceTimestamp('1h');
      expect(result).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/);
    });

    it('should calculate timestamp roughly 1 hour ago', () => {
      const now = new Date();
      const result = calculateSinceTimestamp('1h');
      const since = new Date(result);

      const diff = now.getTime() - since.getTime();
      // Should be close to 1 hour (within 1 second tolerance)
      expect(diff).toBeGreaterThanOrEqual(TIME_UNITS.HOUR - 1000);
      expect(diff).toBeLessThanOrEqual(TIME_UNITS.HOUR + 1000);
    });
  });

  describe('formatBucketLabel', () => {
    const createBucket = (isoString: string): TimeBucket => ({
      bucketStart: isoString,
      bucketEnd: isoString,
      count: 0,
      jobIds: [],
    });

    it('should format short time windows with HH:mm', () => {
      const bucket = createBucket('2025-11-26T14:30:00Z');

      // Format uses local timezone, so just check format pattern
      const result = formatBucketLabel(bucket, '30m');
      expect(result).toMatch(/^\d{2}:\d{2}$/);

      // All short windows should use same format
      expect(formatBucketLabel(bucket, '1h')).toMatch(/^\d{2}:\d{2}$/);
      expect(formatBucketLabel(bucket, '6h')).toMatch(/^\d{2}:\d{2}$/);
      expect(formatBucketLabel(bucket, '24h')).toMatch(/^\d{2}:\d{2}$/);
    });

    it('should format medium time windows with MMM d', () => {
      const bucket = createBucket('2025-11-26T14:30:00Z');

      expect(formatBucketLabel(bucket, '3d')).toBe('Nov 26');
      expect(formatBucketLabel(bucket, '7d')).toBe('Nov 26');
      expect(formatBucketLabel(bucket, '30d')).toBe('Nov 26');
      expect(formatBucketLabel(bucket, '90d')).toBe('Nov 26');
    });

    it('should format the all-time window with MMM yyyy', () => {
      const bucket = createBucket('2025-11-26T14:30:00Z');

      expect(formatBucketLabel(bucket, 'all')).toBe('Nov 2025');
    });
  });

  describe('roundToBucketStart', () => {
    it('should round down to bucket boundary', () => {
      const date = new Date('2025-11-26T14:37:42Z');
      const bucketSize = 10 * TIME_UNITS.MINUTE; // 10 minutes

      const rounded = roundToBucketStart(date, bucketSize);

      expect(rounded.toISOString()).toBe('2025-11-26T14:30:00.000Z');
    });

    it('should handle dates already on boundary', () => {
      const date = new Date('2025-11-26T14:30:00Z');
      const bucketSize = 10 * TIME_UNITS.MINUTE;

      const rounded = roundToBucketStart(date, bucketSize);

      expect(rounded.toISOString()).toBe('2025-11-26T14:30:00.000Z');
    });
  });

  describe('calculateJobDateRange', () => {
    it('should return undefined dates for empty array', () => {
      const result = calculateJobDateRange([]);
      expect(result).toEqual({
        oldestJobDate: undefined,
        newestJobDate: undefined,
      });
    });

    it('should calculate date range for single job', () => {
      const jobs = [{ firstSeenAt: '2025-01-15T10:30:00Z' }];
      const result = calculateJobDateRange(jobs);

      expect(result.oldestJobDate).toBe('2025-01-15T10:30:00.000Z');
      expect(result.newestJobDate).toBe('2025-01-15T10:30:00.000Z');
    });

    it('should calculate date range for multiple jobs', () => {
      const jobs = [
        { firstSeenAt: '2025-01-15T10:30:00Z' },
        { firstSeenAt: '2025-01-10T08:00:00Z' },
        { firstSeenAt: '2025-01-20T16:45:00Z' },
      ];
      const result = calculateJobDateRange(jobs);

      expect(result.oldestJobDate).toBe('2025-01-10T08:00:00.000Z');
      expect(result.newestJobDate).toBe('2025-01-20T16:45:00.000Z');
    });
  });
});

describe('formatAge', () => {
  it('formats seconds, minutes, hours, days', () => {
    expect(formatAge(45)).toBe('45s');
    expect(formatAge(180)).toBe('3m');
    expect(formatAge(5400)).toBe('1.5h');
    expect(formatAge(2 * 86400)).toBe('2d');
  });
});
