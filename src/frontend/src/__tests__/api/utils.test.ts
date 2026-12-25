import { describe, it, expect } from 'vitest';
import { getClientForATS } from '../../api/utils';
import { backendScraperClient } from '../../api/clients/backendScraperClient';

describe('getClientForATS', () => {
  it('returns backendScraperClient for backend-scraper ATS type', () => {
    const client = getClientForATS('backend-scraper');
    expect(client).toBe(backendScraperClient);
  });

  it('throws error for unknown ATS type', () => {
    expect(() => getClientForATS('unknown')).toThrow('Unknown ATS type: unknown');
  });

  it('throws error for empty string', () => {
    expect(() => getClientForATS('')).toThrow('Unknown ATS type: ');
  });
});
