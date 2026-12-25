import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook } from '@testing-library/react';
import type { User } from '../../../features/auth/authService';

const mockIdentify = vi.fn();
const mockReset = vi.fn();

vi.mock('@posthog/react', () => ({
  usePostHog: () => ({ identify: mockIdentify }),
}));

vi.mock('../../../lib/posthogConsent', () => ({
  resetTrackingIdentity: () => mockReset(),
}));

vi.mock('../../../config/posthog', () => ({
  POSTHOG_CONFIG: { isEnabled: true },
}));

const mockUser: User = {
  id: 'user-123',
  providerSubject: 'auth0|abc',
  email: 'test@example.com',
  displayName: 'Test User',
  givenName: 'Test',
  familyName: 'User',
  pictureUrl: null,
  createdAt: '2024-01-01',
  updatedAt: '2024-01-01',
  isAdmin: false,
};

let mockCurrentUser: { user: User | null; loading: boolean; error: null } = {
  user: null,
  loading: false,
  error: null,
};

vi.mock('../../../features/auth/useCurrentUser', () => ({
  useCurrentUser: () => mockCurrentUser,
}));

import { usePostHogIdentify } from '../../../features/analytics/usePostHogIdentify';

describe('usePostHogIdentify', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockCurrentUser = { user: null, loading: false, error: null };
  });

  it('identifies user with providerSubject, email, and isAdmin when user is present', () => {
    mockCurrentUser = { user: mockUser, loading: false, error: null };
    renderHook(() => usePostHogIdentify());
    expect(mockIdentify).toHaveBeenCalledWith('auth0|abc', {
      email: 'test@example.com',
      name: 'Test User',
      isAdmin: false,
    });
  });

  it('does nothing while there is no user, so a page load keeps the consent choice', () => {
    renderHook(() => usePostHogIdentify());
    expect(mockReset).not.toHaveBeenCalled();
    expect(mockIdentify).not.toHaveBeenCalled();
  });

  it('identifies once the user loads', () => {
    const { rerender } = renderHook(() => usePostHogIdentify());

    mockCurrentUser = { user: mockUser, loading: false, error: null };
    rerender();
    expect(mockIdentify).toHaveBeenCalledWith('auth0|abc', expect.any(Object));
  });

  it('resets when user signs out', () => {
    mockCurrentUser = { user: mockUser, loading: false, error: null };
    const { rerender } = renderHook(() => usePostHogIdentify());
    expect(mockIdentify).toHaveBeenCalledTimes(1);

    mockCurrentUser = { user: null, loading: false, error: null };
    rerender();
    expect(mockReset).toHaveBeenCalledTimes(1);
  });
});
