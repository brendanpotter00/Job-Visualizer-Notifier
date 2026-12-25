import { describe, it, expect } from 'vitest';
import { getSoftwareEngineeringTagTexts } from '../../constants/tags';

describe('softwareEngineeringTags', () => {
  describe('getSoftwareEngineeringTagTexts', () => {
    it('should return array of tag texts', () => {
      const texts = getSoftwareEngineeringTagTexts();
      expect(texts).toContain('software engineer');
      expect(texts).toContain('developer');
    });
  });
});
