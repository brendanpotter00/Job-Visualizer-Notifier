import { useCallback, useId, useRef, useState } from 'react';
import Box from '@mui/material/Box';
import Button from '@mui/material/Button';
import FormControlLabel from '@mui/material/FormControlLabel';
import Switch from '@mui/material/Switch';
import Typography from '@mui/material/Typography';
import { useAppSelector } from '../../app/hooks';
import {
  fetchEmailPreferences,
  updateEmailPreferences,
  type EmailPreferences,
} from '../../features/auth/authService';
import { useAuth } from '../../features/auth/useAuth';
import { useFetchWithStatus } from '../../hooks/useFetchWithStatus';

export const DAILY_UPDATES_HELPER =
  'One email a day at 5pm CT, only when more than one new job matches your filters.';

/**
 * One plain line for the two reasons a reader can fix from here. The other
 * reasons (`inactive`, `suppressed`) get nothing: there is no action to name.
 */
const MISSING_LINE: Record<string, string> = {
  email_not_verified: 'Verify your email to get it.',
  no_saved_filters: 'Save a default search to get it.',
};

/** A PUT's answer, and the GET answer it replaced. */
interface SavedPrefs {
  prefs: EmailPreferences;
  basis: EmailPreferences | null;
}

/**
 * The "Daily job updates" switch on Recent Jobs, rendered only when signed in.
 *
 * It is the same setting the digest's unsubscribe link turns off, so turning it
 * back on re-subscribes. A flip shows at once and is put back if the save fails,
 * with one short line saying so. One save at a time: a click while a save is in
 * flight is ignored, so two answers can never arrive out of order.
 *
 * While the setting loads the block keeps its space but stays invisible (as the
 * default-search buttons beside it do), so the switch never shows a guess and
 * the job list below never jumps.
 */
export function DailyUpdatesToggle() {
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
  const helperId = useId();

  if (!signedIn) return null;

  // The last save wins until the next read lands.
  const prefs = saved && saved.basis === data ? saved.prefs : data;

  if (!prefs && error) {
    return (
      <Box sx={{ ml: { sm: 'auto' }, display: 'flex', alignItems: 'center', gap: 1 }}>
        <Typography variant="caption" color="error" role="alert">
          Couldn&apos;t load daily job updates.
        </Typography>
        <Button size="small" onClick={reload}>
          Retry
        </Button>
      </Box>
    );
  }

  const checked = pending ?? prefs?.dailyUpdatesEnabled ?? false;
  const missing = checked && prefs?.eligibleReason ? MISSING_LINE[prefs.eligibleReason] : undefined;

  const handleChange = async (next: boolean) => {
    if (savingRef.current || !prefs) return;
    savingRef.current = true;
    setPending(next);
    setSaveError(null);
    try {
      const updated = await updateEmailPreferences(await getToken(), {
        dailyUpdatesEnabled: next,
      });
      setSaved({ prefs: updated, basis: data });
    } catch {
      setSaveError(`Couldn't turn daily job updates ${next ? 'on' : 'off'}. Try again.`);
    } finally {
      savingRef.current = false;
      setPending(null);
    }
  };

  return (
    // Right end of the default-search row from 600px up; its own line on a phone.
    <Box sx={{ ml: { sm: 'auto' }, visibility: prefs ? 'visible' : 'hidden' }}>
      <FormControlLabel
        control={
          <Switch
            checked={checked}
            onChange={(e) => void handleChange(e.target.checked)}
            // Passing any input slot props drops MUI's own `role="switch"`, so it is restated.
            slotProps={{ input: { role: 'switch', 'aria-describedby': helperId } }}
          />
        }
        label="Daily job updates"
        slotProps={{ typography: { variant: 'body2', sx: { fontWeight: 500 } } }}
      />
      <Typography id={helperId} variant="caption" color="text.secondary" display="block">
        {DAILY_UPDATES_HELPER}
      </Typography>
      {missing && (
        <Typography variant="caption" display="block">
          {missing}
        </Typography>
      )}
      {saveError && (
        <Typography variant="caption" color="error" display="block" role="alert">
          {saveError}
        </Typography>
      )}
    </Box>
  );
}
