import { useEffect, useRef } from 'react';
import { usePostHog } from '@posthog/react';
import { POSTHOG_CONFIG } from '../../config/posthog';
import { resetTrackingIdentity } from '../../lib/posthogConsent';
import { useCurrentUser } from '../auth/useCurrentUser';

export function usePostHogIdentify(): void {
  const posthog = usePostHog();
  const { user } = useCurrentUser();
  const wasIdentified = useRef(false);

  useEffect(() => {
    if (!POSTHOG_CONFIG.isEnabled || !posthog) return;

    if (user) {
      wasIdentified.current = true;
      posthog.identify(user.providerSubject, {
        email: user.email,
        name: user.displayName ?? undefined,
        isAdmin: user.isAdmin,
      });
    } else if (wasIdentified.current) {
      // Only on sign-out. `user` is also null while a page loads.
      wasIdentified.current = false;
      resetTrackingIdentity();
    }
  }, [user, posthog]);
}
