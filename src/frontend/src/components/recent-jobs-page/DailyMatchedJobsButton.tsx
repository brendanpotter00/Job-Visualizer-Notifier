import { useCallback, useRef, useState } from 'react';
import Box from '@mui/material/Box';
import Button from '@mui/material/Button';
import type { SxProps, Theme } from '@mui/material/styles';
import { useAppSelector } from '../../app/hooks';
import { RESPONSIVE } from '../../config/responsive';
import {
  fetchEmailPreferences,
  updateEmailPreferences,
  type EmailPreferences,
} from '../../features/auth/authService';
import { useAuth } from '../../features/auth/useAuth';
import { useFetchWithStatus } from '../../hooks/useFetchWithStatus';

export const DAILY_MATCHED_JOBS_LABEL = 'Daily matched jobs';

/**
 * One plain line for the two reasons a reader can fix from here. The other
 * reasons (`inactive`, `suppressed`) get nothing: there is no action to name.
 */
const MISSING_LINE: Record<string, string> = {
  email_not_verified: 'Verify your email to get it.',
  no_saved_filters: 'Save a default search to get it.',
};

/** A line beside the buttons, in their type size (as the save button's error). */
const NOTE_SX = {
  display: 'inline-flex',
  alignItems: 'center',
  fontSize: RESPONSIVE.control.buttonFontSize,
  lineHeight: 1.4,
} as const;

/**
 * On: the save button's "Default search saved" green, with white text.
 * `success.dark`, not `success.main`: white on the main green is 4.1:1, under
 * AA for this size; on the dark green it is 5.1:1. Unlike that button this one
 * stays clickable (a click turns the email off), so it darkens on hover.
 */
const ON_SX = {
  bgcolor: 'success.dark',
  color: 'common.white',
  '&:hover': { bgcolor: 'success.dark', filter: 'brightness(0.88)' },
} as const;

/** A PUT's answer, and the GET answer it replaced. */
interface SavedPrefs {
  prefs: EmailPreferences;
  basis: EmailPreferences | null;
}

/**
 * The "Daily matched jobs" button on Recent Jobs, the third button of the
 * default-search row, rendered only when signed in. It turns the email digest
 * on and off.
 *
 * Its label never changes; its colour is the state, as the save button's is:
 * solid black while the email is off, the save button's solid green while it is
 * on. `aria-pressed` says the same to a screen reader. A click flips it at once
 * and puts it back if the save fails, with one short line saying so. One save
 * at a time: a click while a save is in flight is ignored, so two answers can
 * never arrive out of order.
 *
 * It is the same setting the digest's unsubscribe link turns off, so turning it
 * back on re-subscribes. While the setting loads the button keeps its space but
 * stays invisible (as the buttons before it do), so it never shows a guess and
 * the row never jumps.
 *
 * Renders a fragment so each piece lands as its own item in the parent's
 * wrapping row.
 */
export function DailyMatchedJobsButton({ sx }: { sx?: SxProps<Theme> }) {
  const { isEnabled, isAuthenticated, getToken } = useAuth();
  const signedIn = isEnabled && isAuthenticated;
  // Saving a default search creates the saved filters the digest needs, so the
  // setting is read again after one: "Save a default search to get it." must
  // not outlive the save.
  const savedSearchKey = useAppSelector((state) =>
    state.defaultSearch.result?.kind === 'saved' ? state.defaultSearch.result.key : null
  );
  const fetcher = useCallback(
    async (signal: AbortSignal) => fetchEmailPreferences(await getToken(), signal),
    [getToken]
  );
  const { data, error, reload } = useFetchWithStatus<EmailPreferences>({
    fetcher,
    deps: [savedSearchKey],
    skip: !signedIn,
  });
  const [saved, setSaved] = useState<SavedPrefs | null>(null);
  const [pending, setPending] = useState<boolean | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const savingRef = useRef(false);

  if (!signedIn) return null;

  // The last save wins until the next read lands.
  const prefs = saved && saved.basis === data ? saved.prefs : data;
  const sxList = Array.isArray(sx) ? sx : [sx];

  if (!prefs && error) {
    return (
      <>
        <Box role="alert" sx={{ ...NOTE_SX, color: 'error.main' }}>
          Couldn&apos;t load daily matched jobs.
        </Box>
        <Button variant="outlined" size="small" onClick={reload} sx={sx}>
          Retry
        </Button>
      </>
    );
  }

  const on = pending ?? prefs?.dailyUpdatesEnabled ?? false;
  const missing = on && prefs?.eligibleReason ? MISSING_LINE[prefs.eligibleReason] : undefined;

  const handleClick = async () => {
    if (savingRef.current || !prefs) return;
    const next = !on;
    savingRef.current = true;
    setPending(next);
    setSaveError(null);
    try {
      const updated = await updateEmailPreferences(await getToken(), {
        dailyUpdatesEnabled: next,
      });
      setSaved({ prefs: updated, basis: data });
    } catch {
      setSaveError(`Couldn't turn daily matched jobs ${next ? 'on' : 'off'}. Try again.`);
    } finally {
      savingRef.current = false;
      setPending(null);
    }
  };

  return (
    <>
      <Button
        variant="contained"
        disableElevation
        size="small"
        aria-pressed={on}
        // Disabled only while it loads (and invisible then): there is nothing to flip yet.
        disabled={!prefs}
        onClick={() => void handleClick()}
        sx={[...sxList, on && ON_SX, !prefs && { visibility: 'hidden' }]}
      >
        {DAILY_MATCHED_JOBS_LABEL}
      </Button>
      {missing && <Box sx={{ ...NOTE_SX, color: 'text.secondary' }}>{missing}</Box>}
      {saveError && (
        <Box role="alert" sx={{ ...NOTE_SX, color: 'error.main' }}>
          {saveError}
        </Box>
      )}
    </>
  );
}
