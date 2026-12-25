import { describe, it, expect, vi, beforeEach } from 'vitest';
import posthog from 'posthog-js';
import {
  getConsentStatus,
  acceptTracking,
  declineTracking,
  resetTrackingIdentity,
} from '../../lib/posthogConsent';

describe('posthogConsent', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(posthog.get_explicit_consent_status).mockReturnValue('pending' as never);
  });

  describe('getConsentStatus', () => {
    it('returns pending when no decision has been made', () => {
      vi.mocked(posthog.get_explicit_consent_status).mockReturnValue('pending' as never);
      expect(getConsentStatus()).toBe('pending');
    });

    it('returns granted after opt-in', () => {
      vi.mocked(posthog.get_explicit_consent_status).mockReturnValue('granted' as never);
      expect(getConsentStatus()).toBe('granted');
    });

    it('returns denied after opt-out', () => {
      vi.mocked(posthog.get_explicit_consent_status).mockReturnValue('denied' as never);
      expect(getConsentStatus()).toBe('denied');
    });
  });

  describe('acceptTracking', () => {
    it('switches persistence to cookies, opts in, and starts recording', () => {
      acceptTracking();
      expect(posthog.set_config).toHaveBeenCalledWith({ persistence: 'localStorage+cookie' });
      expect(posthog.opt_in_capturing).toHaveBeenCalled();
      expect(posthog.startSessionRecording).toHaveBeenCalled();
    });

    it('does NOT fire a manual $pageview (it already fired under cookieless-by-default)', () => {
      // Under the cookieless-by-default init the landing $pageview is captured on load by
      // usePostHogPageview, so re-firing it here would double-count the landing.
      acceptTracking();
      expect(posthog.capture).not.toHaveBeenCalledWith('$pageview');
    });
  });

  describe('declineTracking', () => {
    it('opts out of capturing', () => {
      declineTracking();
      expect(posthog.opt_out_capturing).toHaveBeenCalled();
    });

    it('does not start recording or switch persistence', () => {
      declineTracking();
      expect(posthog.set_config).not.toHaveBeenCalled();
      expect(posthog.startSessionRecording).not.toHaveBeenCalled();
    });
  });

  describe('resetTrackingIdentity', () => {
    // posthog.reset() erases the stored choice, so status reads 'pending' after it.
    const storeChoice = (choice: string) => {
      vi.mocked(posthog.get_explicit_consent_status).mockReturnValue(choice as never);
      vi.mocked(posthog.reset).mockImplementation(() => {
        vi.mocked(posthog.get_explicit_consent_status).mockReturnValue('pending' as never);
      });
    };

    it('stays opted out for a visitor who declined', () => {
      storeChoice('denied');
      resetTrackingIdentity();
      expect(posthog.reset).toHaveBeenCalledTimes(1);
      expect(posthog.opt_out_capturing).toHaveBeenCalledTimes(1);
      expect(posthog.opt_in_capturing).not.toHaveBeenCalled();
    });

    it('stays opted in for a visitor who accepted, without a second opt-in event', () => {
      storeChoice('granted');
      resetTrackingIdentity();
      expect(posthog.opt_in_capturing).toHaveBeenCalledWith({ captureEventName: false });
      expect(posthog.opt_out_capturing).not.toHaveBeenCalled();
    });

    it('makes no choice for a visitor who never answered', () => {
      storeChoice('pending');
      resetTrackingIdentity();
      expect(posthog.opt_in_capturing).not.toHaveBeenCalled();
      expect(posthog.opt_out_capturing).not.toHaveBeenCalled();
    });
  });
});
