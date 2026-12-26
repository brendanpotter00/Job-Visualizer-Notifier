import { describe, it, expect } from 'vitest';
import { US_STATE_NAME_TO_CODE, stripUsSuffix } from '../../lib/location';

describe('locationUtils', () => {
  describe('US_STATE_NAME_TO_CODE / helpers', () => {
    it('reverse-maps full state names to codes (case-insensitive key)', () => {
      expect(US_STATE_NAME_TO_CODE['CALIFORNIA']).toBe('CA');
      expect(US_STATE_NAME_TO_CODE['TEXAS']).toBe('TX');
      expect(US_STATE_NAME_TO_CODE['NEW YORK']).toBe('NY');
    });

    it('stripUsSuffix removes a trailing ", US" and upper-cases', () => {
      expect(stripUsSuffix('California, US')).toBe('CALIFORNIA');
      expect(stripUsSuffix('Texas,US')).toBe('TEXAS');
      expect(stripUsSuffix('Ontario')).toBe('ONTARIO');
    });
  });
});
