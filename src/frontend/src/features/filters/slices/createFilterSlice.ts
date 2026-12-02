import { createSlice, PayloadAction, type CaseReducer } from '@reduxjs/toolkit';
import type {
  GraphFilters,
  ListFilters,
  RecentJobsFilters,
  TimeWindow,
  SearchTag,
} from '../../../types';
import {
  setSearchTags as setSearchTagsUtil,
  addSearchTagToFilters,
  removeSearchTagFromFilters,
  toggleSearchTagMode as toggleSearchTagModeUtil,
  clearSearchTags as clearSearchTagsUtil,
  setLocations,
  addLocationToFilters,
  removeLocationFromFilters,
  clearLocations as clearLocationsUtil,
  toggleSoftwareOnlyInFilters,
  setSoftwareOnlyInFilters,
} from '../utils/filterReducerUtils';

/**
 * Type for filter slice name
 */
export type FilterSliceName = 'graph' | 'list' | 'recentJobs';

/**
 * Union type for all filter types
 */
export type Filters = GraphFilters | ListFilters | RecentJobsFilters;

/**
 * Filter state structure.
 *
 * `hydrated` guards the one-time hydration from saved filters (see the
 * `hydrate{Name}Filters` reducer). Once true, saved-filters hydration is a no-op so
 * later user edits to the filters are never clobbered by a re-run of the
 * hydration effect. It is reset to false on logout via `set{Name}Hydrated`.
 *
 * `userModified` becomes true the moment the user changes any filter in this
 * slice (set/add/remove/toggle/clear of any field). It exists to close a race:
 * the saved-filters queries can resolve *seconds* after mount on a cold-started
 * backend, so a signed-in user can edit the filters (e.g. add a keyword) BEFORE
 * the first hydration runs. `hydrated` is still false at that point, so without
 * this flag the late hydration would `Object.assign` the saved defaults over the
 * user's in-progress edit and silently discard it. Hydration therefore treats a
 * `userModified` slice as off-limits. Reset clears it (next sign-in re-hydrates).
 */
export interface FiltersState<T extends Filters> {
  filters: T;
  hydrated: boolean;
  userModified: boolean;
}

/**
 * A reducer only one slice has. Every one today is a multi-select setter, so
 * the payload is a slug list; widen this type when one is not.
 */
export type SliceOnlyListReducer<T extends Filters> = CaseReducer<
  FiltersState<T>,
  PayloadAction<string[] | undefined>
>;

/**
 * Capitalize first letter of string
 */
function capitalize(str: string): string {
  return str.charAt(0).toUpperCase() + str.slice(1);
}

/**
 * Factory function to create filter slices with identical logic.
 *
 * This eliminates duplication across the graph and recent-jobs filter slices
 * by generating all filter action creators dynamically.
 *
 * @example
 * ```typescript
 * const graphFiltersSlice = createFilterSlice('graph', {
 *   timeWindow: '7d',
 *   searchTags: undefined,
 *   softwareOnly: false,
 * });
 * ```
 *
 * @param name - 'graph', 'list', or 'recentJobs'
 * @param initialFilters - Initial filter values
 * @param sliceReducers - Reducers only this slice has (e.g. the Recent page's
 *   company type), merged in beside the generated ones. They are EDIT actions,
 *   so the `userModified` matcher below covers them by prefix for free. A
 *   NON-edit one would have to be added to `nonEditTypes` (see the invariant).
 * @returns Redux Toolkit slice with all filter actions
 */
export function createFilterSlice<T extends Filters>(
  name: FilterSliceName,
  initialFilters: T,
  sliceReducers: Record<string, SliceOnlyListReducer<T>> = {}
) {
  const capitalizedName = capitalize(name);

  const initialState: FiltersState<T> = {
    filters: initialFilters,
    hydrated: false,
    userModified: false,
  };

  const slice = createSlice({
    name: `${name}Filters`,
    initialState,
    reducers: {
      // Time window
      [`set${capitalizedName}TimeWindow`]: (state, action: PayloadAction<TimeWindow>) => {
        state.filters.timeWindow = action.payload;
      },

      // Search tags (5 actions)
      [`set${capitalizedName}SearchTags`]: (
        state,
        action: PayloadAction<SearchTag[] | undefined>
      ) => {
        setSearchTagsUtil(state.filters, action.payload);
      },
      [`add${capitalizedName}SearchTag`]: (state, action: PayloadAction<SearchTag>) => {
        addSearchTagToFilters(state.filters, action.payload);
      },
      [`remove${capitalizedName}SearchTag`]: (state, action: PayloadAction<string>) => {
        removeSearchTagFromFilters(state.filters, action.payload);
      },
      [`toggle${capitalizedName}SearchTagMode`]: (state, action: PayloadAction<string>) => {
        toggleSearchTagModeUtil(state.filters, action.payload);
      },
      [`clear${capitalizedName}SearchTags`]: (state) => {
        clearSearchTagsUtil(state.filters);
      },

      // Location (4 actions)
      [`set${capitalizedName}Location`]: (state, action: PayloadAction<string[] | undefined>) => {
        setLocations(state.filters, action.payload);
      },
      [`add${capitalizedName}Location`]: (state, action: PayloadAction<string>) => {
        addLocationToFilters(state.filters, action.payload);
      },
      [`remove${capitalizedName}Location`]: (state, action: PayloadAction<string>) => {
        removeLocationFromFilters(state.filters, action.payload);
      },
      [`clear${capitalizedName}Locations`]: (state) => {
        clearLocationsUtil(state.filters);
      },

      // Employment type (1 action)
      [`set${capitalizedName}EmploymentType`]: (
        state,
        action: PayloadAction<string | undefined>
      ) => {
        state.filters.employmentType = action.payload;
      },

      // Enrichment facets (3 actions). Multi-select slug arrays; an empty
      // selection normalizes to `undefined` (the "All" state), mirroring how
      // `remove${Name}Location` collapses an emptied array. Every filter shape
      // owns all three fields, so no slice-name guard is needed.
      //
      // `subcategory` carries children of any of the five categories that have
      // them, and the reducer is deliberately TAXONOMY-AGNOSTIC: validation belongs to
      // the control (`FacetTreeMultiSelect`, which partitions by the child slug
      // set) and to the server (`/api/jobs/search`'s slug validation), not
      // here. A reducer that knew the taxonomy would be a fourth copy of it.
      //
      // All three are EDIT actions, so the `userModified` matcher in
      // `extraReducers` covers them for free. They must NOT be added to
      // `nonEditTypes` — that set is for NON-edit actions only, and listing a
      // setter there would make the edit invisible to the hydration guard and
      // let a late saved-filters hydration clobber a live user selection.
      [`set${capitalizedName}Category`]: (state, action: PayloadAction<string[] | undefined>) => {
        state.filters.category = action.payload?.length ? action.payload : undefined;
      },
      [`set${capitalizedName}Level`]: (state, action: PayloadAction<string[] | undefined>) => {
        state.filters.level = action.payload?.length ? action.payload : undefined;
      },
      [`set${capitalizedName}Subcategory`]: (
        state,
        action: PayloadAction<string[] | undefined>
      ) => {
        state.filters.subcategory = action.payload?.length ? action.payload : undefined;
      },

      // Software only (2 actions) - manages search tags instead of boolean flag
      [`toggle${capitalizedName}SoftwareOnly`]: (state) => {
        toggleSoftwareOnlyInFilters(state.filters);
      },
      [`set${capitalizedName}SoftwareOnly`]: (state, action: PayloadAction<boolean>) => {
        setSoftwareOnlyInFilters(state.filters, action.payload);
      },

      // Hydration from saved filters (2 actions)
      //
      // `hydrate{Name}Filters` applies saved filter values ONCE. The payload is a
      // partial so only the saved-filter-backed fields (timeWindow, location,
      // searchTags) are overwritten.
      //
      // Two guards, both required:
      //   1. `hydrated` — a re-running effect (or a second mount) is a no-op.
      //   2. `userModified` — if the user already edited this slice before the
      //      (possibly cold-started) saved-filters queries resolved, DON'T
      //      overwrite their in-progress edits with the saved defaults. Without
      //      this, a late hydration silently wiped a just-added keyword on the
      //      Recent Jobs / Company pages. We still mark `hydrated` so the effect
      //      won't keep retrying, but we seed nothing.
      [`hydrate${capitalizedName}Filters`]: (state, action: PayloadAction<Partial<T>>) => {
        if (state.hydrated) return;
        state.hydrated = true;
        if (state.userModified) return;
        Object.assign(state.filters, action.payload);
      },
      [`set${capitalizedName}Hydrated`]: (state, action: PayloadAction<boolean>) => {
        state.hydrated = action.payload;
      },

      // Slice-only reducers (see the `sliceReducers` param).
      ...sliceReducers,

      // Reset (1 action). With no payload: back to the initial filters (the site
      // defaults). With a patch: the initial filters, then the patch on top. That
      // is "Reset to default search" for a signed-in reader, whose default is
      // their saved filters, so a field the patch leaves out still clears.
      [`reset${capitalizedName}Filters`]: (
        state,
        action: PayloadAction<Partial<T> | undefined>
      ) => {
        // Use Object.assign to work with Immer's Draft type
        Object.assign(state.filters, initialState.filters, action.payload);
        // Clear the user-edit flag so a subsequent sign-in re-hydrates from the
        // (new) user's saved filters rather than treating the slice as touched.
        state.userModified = false;
      },
    },
    extraReducers: (builder) => {
      // Any user-initiated edit to this slice flips `userModified`, which makes a
      // late saved-filters hydration a no-op (see the hydrate reducer). The matcher
      // is allow-by-DEFAULT: it flips the flag for EVERY action under
      // `${name}Filters/` EXCEPT the non-edit actions listed in `nonEditTypes`
      // (hydration / the hydrated flag / reset). Using a matcher keeps this DRY
      // across all generated edit reducers.
      //
      // MAINTENANCE INVARIANT: this is correct only while every NON-edit action on
      // this slice is listed in `nonEditTypes`. A new EDIT action is covered for
      // free. But a new NON-edit action (e.g. a loading/error/another-flag setter)
      // MUST be added to `nonEditTypes` too — otherwise it is wrongly treated as a
      // user edit and silently suppresses saved-filters hydration.
      const slicePrefix = `${name}Filters/`;
      const nonEditTypes = new Set<string>([
        `${slicePrefix}hydrate${capitalizedName}Filters`,
        `${slicePrefix}set${capitalizedName}Hydrated`,
        `${slicePrefix}reset${capitalizedName}Filters`,
      ]);
      builder.addMatcher(
        (action): action is { type: string } =>
          typeof (action as { type?: unknown }).type === 'string' &&
          (action as { type: string }).type.startsWith(slicePrefix) &&
          !nonEditTypes.has((action as { type: string }).type),
        (state) => {
          state.userModified = true;
        }
      );
    },
  });

  // Return the slice - TypeScript will infer action types from the actual implementation
  return slice;
}
