import { describe, it, expect } from 'vitest';
import uiReducer, { setHideAdminFeatures, setDemoModeEnabled } from '../../../features/ui/uiSlice';

describe('uiSlice — hideAdminFeatures (demo-only, ephemeral)', () => {
  it('defaults hideAdminFeatures to false', () => {
    const state = uiReducer(undefined, { type: '@@INIT' });
    expect(state.hideAdminFeatures).toBe(false);
  });
});

describe('uiSlice — demoModeEnabled (demo-only, ephemeral)', () => {
  it('defaults demoModeEnabled to false', () => {
    const state = uiReducer(undefined, { type: '@@INIT' });
    expect(state.demoModeEnabled).toBe(false);
  });
});
