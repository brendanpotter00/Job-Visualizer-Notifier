import { useCallback, useRef, useState } from 'react';
import Box from '@mui/material/Box';
import Button from '@mui/material/Button';
import { alpha } from '@mui/material/styles';
import type { SxProps, Theme } from '@mui/material/styles';
import CheckIcon from '@mui/icons-material/Check';
import MailOutlineIcon from '@mui/icons-material/MailOutline';
import { useAppSelector } from '../../app/hooks';
import { RESPONSIVE } from '../../config/responsive';
import {
  fetchEmailPreferences,
  updateEmailPreferences,
  type EmailPreferences,
} from '../../features/auth/authService';
import { useAuth } from '../../features/auth/useAuth';
import { useFetchWithStatus } from '../../hooks/useFetchWithStatus';
import { VISUALLY_HIDDEN_SX } from '../../lib/visuallyHidden';

/** The label while the email is off: what a click does. */
export const DAILY_EMAIL_OFF_LABEL = 'Email me new matches';
/** The label while it is on: what is happening. */
export const DAILY_EMAIL_ON_LABEL = 'Emailing you daily';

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
 * On: a light green wash with a `success.dark` outline and text, so it reads as
 * "on" without being a second solid green button beside "Default search
 * saved". `success.dark` text on the wash is about 5:1, over AA.
 */
const ON_SX = {
  color: 'success.dark',
  borderColor: 'success.dark',
  bgcolor: (theme: Theme) => alpha(theme.palette.success.main, 0.1),
  '&:hover': {
    borderColor: 'success.dark',
    bgcolor: (theme: Theme) => alpha(theme.palette.success.main, 0.18),
  },
} as const;

/** A PUT's answer, and the GET answer it replaced. */
interface SavedPrefs {
  prefs: EmailPreferences;
  basis: EmailPreferences | null;
}

/**
 * The daily email button on Recent Jobs, the third button of the default-search
 * row, rendered only when signed in. It turns the email digest on and off.
 *
 * Its label is the state, with a mail icon so it reads as email: outlined
 * "Email me new matches" while off (what a click does), a light green
 * "Emailing you daily" with a check while on. Both labels share one grid cell,
 * so the button keeps the width of the longer one and nothing jumps. The label
 * changes with the state, so there is no `aria-pressed` (a toggle button's name
 * must not change); a polite status line says "Daily email on" / "off" after a
 * click. A click shows at once and is put back if the save fails, with one
 * short line saying so. One save at a time: a click while a save is in flight
 * is ignored, so two answers can never arrive out of order.
 *
 * It is the same setting the digest's unsubscribe link turns off, so turning it
 * back on re-subscribes. While the setting loads the button keeps its space but
 * stays invisible (as the buttons before it do), so it never shows a guess.
 *
 * Behind the digest's feature flag: it renders only when the backend says the
 * email is `available` to this reader (`EMAIL_DIGEST_ENABLED` on, or a test
 * recipient). Anything else, a failed load included, renders nothing: a reader
 * the flag leaves out never sees the button, an error or a Retry.
 *
 * Renders a fragment so each piece lands as its own item in the parent's
 * wrapping row.
 */
export function DailyEmailButton({ sx }: { sx?: SxProps<Theme> }) {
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
  const { data, error } = useFetchWithStatus<EmailPreferences>({
    fetcher,
    deps: [savedSearchKey],
    skip: !signedIn,
  });
  const [saved, setSaved] = useState<SavedPrefs | null>(null);
  const [pending, setPending] = useState<boolean | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [announce, setAnnounce] = useState('');
  const savingRef = useRef(false);

  if (!signedIn) return null;

  // The last save wins until the next read lands.
  const prefs = saved && saved.basis === data ? saved.prefs : data;
  const sxList = Array.isArray(sx) ? sx : [sx];

  // Fails closed: not available to this reader, or the setting would not load
  // (the flag is unknown, so it might not be).
  if ((!prefs && error) || (prefs && !prefs.available)) return null;

  const on = pending ?? prefs?.dailyUpdatesEnabled ?? false;
  const missing = on && prefs?.eligibleReason ? MISSING_LINE[prefs.eligibleReason] : undefined;

  const handleClick = async () => {
    if (savingRef.current || !prefs) return;
    const next = !on;
    savingRef.current = true;
    setPending(next);
    setSaveError(null);
    setAnnounce(next ? 'Daily email on' : 'Daily email off');
    try {
      const updated = await updateEmailPreferences(await getToken(), {
        dailyUpdatesEnabled: next,
      });
      setSaved({ prefs: updated, basis: data });
    } catch {
      setAnnounce('');
      setSaveError(`Couldn't turn the daily email ${next ? 'on' : 'off'}. Try again.`);
    } finally {
      savingRef.current = false;
      setPending(null);
    }
  };

  const label = (shown: boolean, onLabel: boolean) => (
    <Box
      component="span"
      sx={{
        gridArea: '1 / 1',
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 0.75,
        // A visible child would show through a hidden button, and a hidden one
        // stays out of the accessible name.
        visibility: shown ? 'visible' : 'hidden',
      }}
    >
      <MailOutlineIcon sx={{ fontSize: '1.15em' }} aria-hidden />
      {onLabel ? DAILY_EMAIL_ON_LABEL : DAILY_EMAIL_OFF_LABEL}
      {onLabel && <CheckIcon sx={{ fontSize: '1.05em' }} aria-hidden />}
    </Box>
  );

  return (
    <>
      <Button
        variant="outlined"
        size="small"
        // Disabled only while it loads (and invisible then): there is nothing to flip yet.
        disabled={!prefs}
        onClick={() => void handleClick()}
        sx={[...sxList, on && ON_SX, !prefs && { visibility: 'hidden' }]}
      >
        <Box component="span" sx={{ display: 'inline-grid' }}>
          {label(Boolean(prefs) && !on, false)}
          {label(Boolean(prefs) && on, true)}
        </Box>
      </Button>
      {missing && <Box sx={{ ...NOTE_SX, color: 'text.secondary' }}>{missing}</Box>}
      {saveError && (
        <Box role="alert" sx={{ ...NOTE_SX, color: 'error.main' }}>
          {saveError}
        </Box>
      )}
      <Box role="status" sx={VISUALLY_HIDDEN_SX}>
        {announce}
      </Box>
    </>
  );
}
