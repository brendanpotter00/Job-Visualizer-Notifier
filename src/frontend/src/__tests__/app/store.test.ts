import { describe, it, expect } from 'vitest';
import { store } from '../../app/store';

describe('Redux Store', () => {
  it('should have correct initial filters state', () => {
    const state = store.getState();

    expect(state.graphFilters.filters.timeWindow).toBe('90d');
    expect(state.graphFilters.filters.softwareOnly).toBe(false);
    expect(state.graphFilters.filters.searchTags).toBeUndefined();
  });
});
