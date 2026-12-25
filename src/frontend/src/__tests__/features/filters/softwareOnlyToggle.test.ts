import { describe, it, expect } from 'vitest';
import graphFiltersReducer, {
  setGraphSoftwareOnly,
  type GraphFiltersState,
} from '../../../features/filters/slices/graphFiltersSlice';
import { SOFTWARE_ENGINEERING_TAGS } from '../../../constants/tags';

describe('Software Engineering Toggle - Graph Filters', () => {
  const initialState: GraphFiltersState = {
    filters: {
      timeWindow: '30d',
      searchTags: undefined,
      softwareOnly: false,
    },
    hydrated: false,
    userModified: false,
  };

  describe('setGraphSoftwareOnly', () => {
    it('should add all SE tags when set to true', () => {
      const newState = graphFiltersReducer(initialState, setGraphSoftwareOnly(true));

      expect(newState.filters.searchTags).toHaveLength(6);
      expect(newState.filters.softwareOnly).toBe(true);
    });

    it('should remove all SE tags when set to false', () => {
      const stateWithTags: GraphFiltersState = {
        filters: {
          timeWindow: '30d',
          searchTags: [...SOFTWARE_ENGINEERING_TAGS],
          softwareOnly: true,
        },
        hydrated: false,
        userModified: false,
      };

      const newState = graphFiltersReducer(stateWithTags, setGraphSoftwareOnly(false));

      expect(newState.filters.searchTags).toBeUndefined();
      expect(newState.filters.softwareOnly).toBe(false);
    });
  });
});
