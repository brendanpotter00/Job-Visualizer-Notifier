import { createSlice, PayloadAction } from '@reduxjs/toolkit';
import type { RootState } from '../../app/store';

/**
 * UI state (the graph modal and the admin demo switches)
 */
export interface UIState {
  /** Graph bucket detail modal */
  graphModal: {
    open: boolean;
    bucketStart?: string;
    bucketEnd?: string;
    filteredJobIds?: string[];
  };

  /**
   * Demo-only: when true, hide admin-only UI affordances (the Admin section
   * in the sidebar). Ephemeral and not persisted — resets to false on refresh.
   */
  hideAdminFeatures: boolean;

  /**
   * Demo-only: when true, the Recent Job Postings page swaps its live feed for a
   * curated set of sample software-engineering listings (see features/jobs/demoJobs.ts).
   * Ephemeral and not persisted — resets to false on refresh.
   */
  demoModeEnabled: boolean;
}

const initialState: UIState = {
  graphModal: {
    open: false,
  },
  hideAdminFeatures: false,
  demoModeEnabled: false,
};

interface OpenGraphModalPayload {
  bucketStart: string;
  bucketEnd: string;
  filteredJobIds: string[];
}

const uiSlice = createSlice({
  name: 'ui',
  initialState,
  reducers: {
    openGraphModal(state, action: PayloadAction<OpenGraphModalPayload>) {
      state.graphModal = {
        open: true,
        ...action.payload,
      };
    },
    closeGraphModal(state) {
      state.graphModal = {
        open: false,
      };
    },
    setHideAdminFeatures(state, action: PayloadAction<boolean>) {
      state.hideAdminFeatures = action.payload;
    },
    setDemoModeEnabled(state, action: PayloadAction<boolean>) {
      state.demoModeEnabled = action.payload;
    },
  },
});

export const { openGraphModal, closeGraphModal, setHideAdminFeatures, setDemoModeEnabled } =
  uiSlice.actions;

/**
 * Admin-only "Demo mode" flag. When true, the Recent Job Postings page swaps its
 * live feed for the curated DEMO_JOBS sample set (see features/jobs/demoJobs.ts).
 * UI-gated to admins; ephemeral (not persisted, resets on refresh).
 */
export const selectDemoModeEnabled = (state: RootState) => state.ui.demoModeEnabled;

export default uiSlice.reducer;
