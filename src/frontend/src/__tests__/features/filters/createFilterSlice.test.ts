import { describe, it, expect } from 'vitest';
import { createFilterSlice, type FilterSliceName } from '../../../features/filters/slices/createFilterSlice';
import type {
  GraphFilters,
  ListFilters,
  RecentJobsFilters,
  TimeWindow,
} from '../../../types';

describe('createFilterSlice', () => {
  describe('Factory Pattern', () => {
    it('should have all expected actions', () => {
      const initialFilters: GraphFilters = {
        timeWindow: '30d',
        searchTags: undefined,
        softwareOnly: false,
      };

      const slice = createFilterSlice('graph', initialFilters);
      const actionNames = Object.keys(slice.actions);

      // Verify all expected actions exist
      const expectedActions = [
        'setGraphTimeWindow',
        'setGraphSearchTags',
        'addGraphSearchTag',
        'removeGraphSearchTag',
        'toggleGraphSearchTagMode',
        'clearGraphSearchTags',
        'setGraphLocation',
        'addGraphLocation',
        'removeGraphLocation',
        'clearGraphLocations',
        'setGraphEmploymentType',
        'setGraphCategory',
        'setGraphLevel',
        'setGraphSubcategory',
        'toggleGraphSoftwareOnly',
        'setGraphSoftwareOnly',
        'hydrateGraphFilters',
        'setGraphHydrated',
        'resetGraphFilters',
      ];

      expectedActions.forEach((actionName) => {
        expect(actionNames).toContain(actionName);
      });

      expect(actionNames).toHaveLength(19);
      expect(actionNames.filter((n) => /Compan/.test(n))).toEqual([]);
    });
  });

  describe('Reducer Behavior', () => {
    it('resets to the initial filters, then applies a given patch on top', () => {
      // Every key listed, as the real slices do: a reset only clears keys
      // present on the initial filters.
      const initialFilters: GraphFilters = {
        timeWindow: '30d',
        searchTags: undefined,
        softwareOnly: false,
        location: undefined,
        level: undefined,
      };
      const slice = createFilterSlice('graph', initialFilters);
      const state = {
        filters: {
          ...initialFilters,
          timeWindow: '7d' as TimeWindow,
          location: ['SF'],
          level: ['senior'],
        },
        hydrated: true,
        userModified: true,
      };

      const newState = slice.reducer(state, {
        type: 'graphFilters/resetGraphFilters',
        payload: { timeWindow: '24h', level: ['entry'] },
      });

      // The patch wins; a field it leaves out (location) is back to its initial value.
      expect(newState.filters).toEqual({ ...initialFilters, timeWindow: '24h', level: ['entry'] });
      expect(newState.userModified).toBe(false);
    });

    it('should set employment type correctly', () => {
      const initialFilters: ListFilters = {
        timeWindow: '30d',
        searchTags: undefined,
        softwareOnly: false,
      };

      const slice = createFilterSlice('list', initialFilters);
      const initialState = { filters: initialFilters, hydrated: false, userModified: false };

      const newState = slice.reducer(initialState, {
        type: 'listFilters/setListEmploymentType',
        payload: 'Full-time',
      });

      expect(newState.filters.employmentType).toBe('Full-time');
    });
  });

  describe('Search Tag Actions', () => {
    it('should add search tag to undefined array', () => {
      const initialFilters: GraphFilters = {
        timeWindow: '30d',
        searchTags: undefined,
        softwareOnly: false,
      };

      const slice = createFilterSlice('graph', initialFilters);
      const initialState = { filters: initialFilters, hydrated: false, userModified: false };

      const newState = slice.reducer(initialState, {
        type: 'graphFilters/addGraphSearchTag',
        payload: { text: 'engineer', mode: 'include' as const },
      });

      expect(newState.filters.searchTags).toHaveLength(1);
      expect(newState.filters.searchTags?.[0].text).toBe('engineer');
    });

    it('should add search tag to existing array', () => {
      const initialFilters: GraphFilters = {
        timeWindow: '30d',
        searchTags: [{ text: 'frontend', mode: 'include' }],
        softwareOnly: false,
      };

      const slice = createFilterSlice('graph', initialFilters);
      const initialState = { filters: initialFilters, hydrated: false, userModified: false };

      const newState = slice.reducer(initialState, {
        type: 'graphFilters/addGraphSearchTag',
        payload: { text: 'backend', mode: 'include' as const },
      });

      expect(newState.filters.searchTags).toHaveLength(2);
      expect(newState.filters.searchTags?.map((t) => t.text)).toEqual(['frontend', 'backend']);
    });

    it('should remove search tag by text', () => {
      const initialFilters: GraphFilters = {
        timeWindow: '30d',
        searchTags: [
          { text: 'frontend', mode: 'include' },
          { text: 'backend', mode: 'include' },
        ],
        softwareOnly: false,
      };

      const slice = createFilterSlice('graph', initialFilters);
      const initialState = { filters: initialFilters, hydrated: false, userModified: false };

      const newState = slice.reducer(initialState, {
        type: 'graphFilters/removeGraphSearchTag',
        payload: 'frontend',
      });

      expect(newState.filters.searchTags).toHaveLength(1);
      expect(newState.filters.searchTags?.[0].text).toBe('backend');
    });

    it('should toggle search tag mode (include <-> exclude)', () => {
      const initialFilters: GraphFilters = {
        timeWindow: '30d',
        searchTags: [{ text: 'frontend', mode: 'include' }],
        softwareOnly: false,
      };

      const slice = createFilterSlice('graph', initialFilters);
      const initialState = { filters: initialFilters, hydrated: false, userModified: false };

      const newState = slice.reducer(initialState, {
        type: 'graphFilters/toggleGraphSearchTagMode',
        payload: 'frontend',
      });

      expect(newState.filters.searchTags?.[0].mode).toBe('exclude');
    });

    it('should clear all search tags (set to undefined)', () => {
      const initialFilters: GraphFilters = {
        timeWindow: '30d',
        searchTags: [
          { text: 'frontend', mode: 'include' },
          { text: 'backend', mode: 'include' },
        ],
        softwareOnly: false,
      };

      const slice = createFilterSlice('graph', initialFilters);
      const initialState = { filters: initialFilters, hydrated: false, userModified: false };

      const newState = slice.reducer(initialState, {
        type: 'graphFilters/clearGraphSearchTags',
        payload: undefined,
      });

      expect(newState.filters.searchTags).toBeUndefined();
    });
  });

  describe('Location Actions', () => {
    it('should add location to filters', () => {
      const initialFilters: GraphFilters = {
        timeWindow: '30d',
        searchTags: undefined,
        softwareOnly: false,
      };

      const slice = createFilterSlice('graph', initialFilters);
      const initialState = { filters: initialFilters, hydrated: false, userModified: false };

      const newState = slice.reducer(initialState, {
        type: 'graphFilters/addGraphLocation',
        payload: 'San Francisco, CA',
      });

      expect(newState.filters.location).toContain('San Francisco, CA');
    });

    it('should remove location from filters', () => {
      const initialFilters: GraphFilters = {
        timeWindow: '30d',
        searchTags: undefined,
        softwareOnly: false,
        location: ['San Francisco, CA', 'New York, NY'],
      };

      const slice = createFilterSlice('graph', initialFilters);
      const initialState = { filters: initialFilters, hydrated: false, userModified: false };

      const newState = slice.reducer(initialState, {
        type: 'graphFilters/removeGraphLocation',
        payload: 'San Francisco, CA',
      });

      expect(newState.filters.location).toEqual(['New York, NY']);
    });

    it('should clear all locations', () => {
      const initialFilters: GraphFilters = {
        timeWindow: '30d',
        searchTags: undefined,
        softwareOnly: false,
        location: ['San Francisco, CA', 'New York, NY'],
      };

      const slice = createFilterSlice('graph', initialFilters);
      const initialState = { filters: initialFilters, hydrated: false, userModified: false };

      const newState = slice.reducer(initialState, {
        type: 'graphFilters/clearGraphLocations',
        payload: undefined,
      });

      expect(newState.filters.location).toBeUndefined();
    });
  });

  describe('subcategory reducer (the third enrichment facet)', () => {
    const baseFilters: GraphFilters = {
      timeWindow: '30d',
      softwareOnly: false,
    };

    function reduce(payload: string[] | undefined) {
      const slice = createFilterSlice('graph', baseFilters);
      return slice.reducer(
        { filters: { ...baseFilters }, hydrated: false, userModified: false },
        { type: 'graphFilters/setGraphSubcategory', payload }
      );
    }

    it('normalizes [] to undefined (the All state)', () => {
      expect(reduce([]).filters.subcategory).toBeUndefined();
    });

    it('normalizes undefined to undefined', () => {
      expect(reduce(undefined).filters.subcategory).toBeUndefined();
    });

    it('is an EDIT action: it flips userModified and a later hydration is a no-op', () => {
      // The subcategory setter must NOT be in `nonEditTypes`. If it were, the
      // hydration guard would not see the edit and a late saved-filters
      // hydration would silently clobber the user's live selection.
      const slice = createFilterSlice('graph', baseFilters);

      let state = slice.reducer(slice.getInitialState(), {
        type: 'graphFilters/setGraphSubcategory',
        payload: ['backend'],
      });
      expect(state.userModified).toBe(true);

      state = slice.reducer(state, {
        type: 'graphFilters/hydrateGraphFilters',
        payload: { subcategory: ['frontend'] },
      });

      expect(state.filters.subcategory).toEqual(['backend']);
      expect(state.hydrated).toBe(true);
    });
  });

  describe('userModified guard (saved-filters hydration race)', () => {
    const baseFilters: GraphFilters = {
      timeWindow: '7d',
      searchTags: undefined,
      softwareOnly: false,
    };
    const addRust = {
      type: 'graphFilters/addGraphSearchTag',
      payload: { text: 'rust', mode: 'include' as const },
    };
    const hydrate = {
      type: 'graphFilters/hydrateGraphFilters',
      payload: {
        timeWindow: '30d' as TimeWindow,
        searchTags: [{ text: 'golang', mode: 'include' as const }],
      },
    };

    it('does NOT clobber a keyword the user added before a late hydration', () => {
      const slice = createFilterSlice('graph', baseFilters);

      // User adds a keyword while the saved-filters queries are still pending
      // (hydrated is still false — this is the cold-start window).
      let state = slice.reducer(slice.getInitialState(), addRust);
      expect(state.userModified).toBe(true);
      expect(state.hydrated).toBe(false);

      // Hydration finally lands with the saved default list.
      state = slice.reducer(state, hydrate);

      // The user's in-progress edit survives; the saved defaults are NOT applied
      // over it (this is the bug: a late hydration used to wipe "rust").
      expect(state.filters.searchTags).toEqual([{ text: 'rust', mode: 'include' }]);
      expect(state.filters.timeWindow).toBe('7d');
      // ...but hydration is marked done so the effect won't keep retrying.
      expect(state.hydrated).toBe(true);
    });

    it('reset clears userModified so the next sign-in can re-hydrate', () => {
      const slice = createFilterSlice('graph', baseFilters);

      let state = slice.reducer(slice.getInitialState(), addRust);
      expect(state.userModified).toBe(true);

      state = slice.reducer(state, {
        type: 'graphFilters/resetGraphFilters',
        payload: undefined,
      });
      expect(state.userModified).toBe(false);
      expect(state.filters).toEqual(baseFilters);

      // After reset, a hydration seeds defaults again (slice is pristine).
      state = slice.reducer(state, hydrate);
      expect(state.filters.searchTags).toEqual([{ text: 'golang', mode: 'include' }]);
    });
  });

  // The matcher and its `nonEditTypes` denylist are regenerated per
  // `createFilterSlice` call from name-derived action-type strings, so a
  // name-derivation bug (or a dropped non-edit type) would be slice-specific.
  // We therefore prove the same behavior directly for EVERY slice name the
  // factory supports — not just `graph` — by building each slice via the factory
  // (no store) and dispatching against a PRISTINE initial state.
  //
  // Per slice we assert:
  //   (a) its OWN edit actions flip `userModified` → true (including a
  //       no-op-guarded edit valid for that slice's filter shape), and
  //   (b) its OWN hydrate / setHydrated / reset actions do NOT flip
  //       `userModified` (the `!nonEditTypes.has(...)` exclusion branch). This is
  //       the one matcher branch with no other behavioral coverage and it guards
  //       the denylist-maintenance invariant documented on `extraReducers`.
  describe('userModified matcher — per-slice coverage', () => {
    function capitalize(s: string): string {
      return s.charAt(0).toUpperCase() + s.slice(1);
    }

    type SliceCase = {
      name: FilterSliceName;
      // Build the slice's initial filters with the correct shape for this name.
      makeSlice: () => ReturnType<typeof createFilterSlice>;
      // Two representative EDIT actions: a scalar setter and a plain
      // multi-select edit.
      editActions: { type: string; payload: unknown }[];
    };

    const graphInitial: GraphFilters = {
      timeWindow: '7d',
      searchTags: undefined,
      softwareOnly: false,
    };
    const listInitial: ListFilters = {
      timeWindow: '7d',
      searchTags: undefined,
      softwareOnly: false,
    };
    const recentJobsInitial: RecentJobsFilters = {
      timeWindow: '3h',
      searchTags: undefined,
      softwareOnly: false,
    };

    const cases: SliceCase[] = [
      {
        name: 'graph',
        makeSlice: () => createFilterSlice('graph', graphInitial),
        editActions: [
          { type: 'graphFilters/setGraphTimeWindow', payload: '30d' as TimeWindow },
          { type: 'graphFilters/addGraphLocation', payload: 'Austin, TX' },
        ],
      },
      {
        name: 'list',
        makeSlice: () => createFilterSlice('list', listInitial),
        editActions: [
          { type: 'listFilters/setListTimeWindow', payload: '30d' as TimeWindow },
          { type: 'listFilters/addListLocation', payload: 'Austin, TX' },
        ],
      },
      {
        name: 'recentJobs',
        makeSlice: () => createFilterSlice('recentJobs', recentJobsInitial),
        editActions: [
          { type: 'recentJobsFilters/setRecentJobsTimeWindow', payload: '24h' as TimeWindow },
          { type: 'recentJobsFilters/addRecentJobsLocation', payload: 'Austin, TX' },
        ],
      },
    ];

    describe.each(cases)('$name slice', ({ name, makeSlice, editActions }) => {
      const cap = capitalize(name);
      const prefix = `${name}Filters/`;

      it.each(editActions)('flips userModified=true on edit $type', (action) => {
        const slice = makeSlice();
        const next = slice.reducer(slice.getInitialState(), action);
        expect(next.userModified).toBe(true);
      });

      it(`does NOT flip userModified on hydrate${cap}Filters (and still hydrates)`, () => {
        const slice = makeSlice();
        const next = slice.reducer(slice.getInitialState(), {
          type: `${prefix}hydrate${cap}Filters`,
          payload: { timeWindow: '30d' as TimeWindow },
        });
        expect(next.userModified).toBe(false);
        // Pristine slice → seeding is applied and the slice is marked hydrated.
        expect(next.hydrated).toBe(true);
        expect(next.filters.timeWindow).toBe('30d');
      });

      it(`does NOT flip userModified on set${cap}Hydrated(true)`, () => {
        const slice = makeSlice();
        const next = slice.reducer(slice.getInitialState(), {
          type: `${prefix}set${cap}Hydrated`,
          payload: true,
        });
        expect(next.userModified).toBe(false);
        expect(next.hydrated).toBe(true);
      });

      it(`does NOT flip userModified on reset${cap}Filters`, () => {
        const slice = makeSlice();
        const next = slice.reducer(slice.getInitialState(), {
          type: `${prefix}reset${cap}Filters`,
          payload: undefined,
        });
        expect(next.userModified).toBe(false);
      });
    });
  });
});
