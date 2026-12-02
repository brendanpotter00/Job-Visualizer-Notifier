import { useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import Box from '@mui/material/Box';
import Button from '@mui/material/Button';
import type { SxProps, Theme } from '@mui/material/styles';
import { useAppDispatch, useAppSelector } from '../../app/hooks';
import { RESPONSIVE } from '../../config/responsive';
import { ROUTES } from '../../config/routes';
import { trackSignInClick } from '../../features/analytics/events';
import { useAuth } from '../../features/auth/useAuth';
import {
  defaultSearchFromFilters,
  defaultSearchFromSaved,
  defaultSearchKey,
  toRecentFiltersPatch,
} from '../../features/defaultSearch/defaultSearch';
import {
  clearPendingDefaultSearch,
  writePendingDefaultSearch,
} from '../../features/defaultSearch/pendingDefaultSearch';
import { useSaveDefaultSearch } from '../../features/defaultSearch/useSaveDefaultSearch';
import { selectRecentJobsFilters } from '../../features/filters/selectors/recentJobsSelectors';
import {
  recentJobsInitialFilters,
  resetRecentJobsFilters,
} from '../../features/filters/slices/recentJobsFiltersSlice';
import {
  useGetKeywordListsQuery,
  useGetSavedFiltersQuery,
} from '../../features/savedFilters/savedFiltersApi';
import { VISUALLY_HIDDEN_SX } from '../../lib/visuallyHidden';
import { ButtonSkeleton } from './ButtonSkeleton';

const SIGN_IN_ERROR = "Couldn't open sign-in. Try again.";

/** The site defaults: the default search of a reader with nothing saved (signed out). */
const SITE_DEFAULT_SEARCH = defaultSearchFromFilters(recentJobsInitialFilters);
const SITE_DEFAULT_KEY = defaultSearchKey(SITE_DEFAULT_SEARCH);

/** The error beside the buttons, in the buttons' type size. */
const ERROR_SX = {
  display: 'inline-flex',
  alignItems: 'center',
  fontSize: RESPONSIVE.control.buttonFontSize,
  lineHeight: 1.4,
  color: 'error.main',
} as const;

/**
 * On the saved default the button IS the confirmation: solid green with white
 * text (no icon), so it reads as "saved", not as a dead gray control. It is still
 * disabled (nothing to save). `success.dark`, not `success.main`: white on the
 * main green is 4.1:1, under AA for this size; on the dark green it is 5.1:1.
 */
const SAVED_SX = {
  '&.Mui-disabled': { bgcolor: 'success.dark', color: 'common.white' },
} as const;

type SaveLabel = 'save' | 'update' | 'saved' | 'saving';

const SAVE_LABELS: Record<SaveLabel, ReactNode> = {
  save: 'Save default search',
  update: 'Update default search',
  saved: 'Default search saved',
  saving: 'Saving…',
};

type ResetLabel = 'reset' | 'clear';

const RESET_LABELS: Record<ResetLabel, string> = {
  reset: 'Reset to default search',
  clear: 'Clear filters',
};

/**
 * Every label in `labels` stacked in one grid cell, only `shown` visible, so the
 * button keeps the width of the longest and nothing beside it jumps when the
 * label changes. `shown` null hides them all (a button that is still settling).
 */
function StackedLabels<K extends string>({
  labels,
  text,
  shown,
}: {
  labels: K[];
  text: Record<K, ReactNode>;
  shown: K | null;
}) {
  return (
    <Box component="span" sx={{ display: 'inline-grid', justifyItems: 'center' }}>
      {labels.map((key) => (
        <Box
          component="span"
          key={key}
          sx={{
            gridArea: '1 / 1',
            display: 'inline-flex',
            alignItems: 'center',
            gap: 0.5,
            // A visible child would show through a hidden button.
            visibility: key === shown ? 'visible' : 'hidden',
          }}
        >
          {text[key]}
        </Box>
      ))}
    </Box>
  );
}

/**
 * The default-search buttons on Recent Jobs, left to right:
 *
 * 1. Save / Update default search. Saves every current filter as the reader's
 *    default, so the page opens on it next time. A solid black button (the
 *    theme's primary); Reset stays outlined, so the two don't compete.
 *    - Signed in, on the saved default: solid green, "Default search saved".
 *      The button is the confirmation; there is no message beside it.
 *    - Signed in, filters changed: "Update default search".
 *    - Signed out: "Save default search", never the check (nothing is saved).
 *      Grayed out (the standard disabled fill) on the site defaults. A click
 *      stores the search and sends the reader to sign in; the load they come
 *      back to saves it (`useApplyPendingDefaultSearch`).
 *    - Invisible (its space kept) while auth or the saved filters are loading,
 *      grayed out if they failed, and "Saving…" while a save is in flight. Not
 *      rendered when auth is not configured.
 * 2. Reset to default search / Clear filters, outlined.
 *    - Signed in, it is always there, so the row (with the daily-email button
 *      after it) never changes shape: "Reset to default search" while the
 *      filters differ from the saved default (puts it back), "Clear filters" on
 *      it (back to the site defaults: all time, nothing selected; grayed out
 *      when that is already the screen). Invisible (its space kept) while the
 *      save button is, and grayed out while a save is in flight or the saved
 *      filters failed to load.
 *    - Signed out, or auth not configured: "Reset to default search" only
 *      while the filters differ from the site defaults, and it puts those back.
 *      It sits on the right, so nothing moves when it appears.
 *
 * Renders a fragment so each piece lands as its own item in the parent's
 * wrapping row.
 */
export function DefaultSearchButtons({ sx }: { sx?: SxProps<Theme> }) {
  const dispatch = useAppDispatch();
  const { isEnabled, isAuthenticated, isLoading, loginWithReturnTo } = useAuth();
  const signedIn = isEnabled && isAuthenticated;
  const filters = useAppSelector(selectRecentJobsFilters);
  const hydrated = useAppSelector((state) => state.recentJobsFilters.hydrated);
  const { saving, result } = useAppSelector((state) => state.defaultSearch);
  const savedQuery = useGetSavedFiltersQuery(undefined, { skip: !signedIn });
  const listsQuery = useGetKeywordListsQuery(undefined, { skip: !signedIn });
  const { save } = useSaveDefaultSearch();
  const [signInFailedKey, setSignInFailedKey] = useState<string | null>(null);

  const live = useMemo(() => defaultSearchFromFilters(filters), [filters]);
  const liveKey = useMemo(() => defaultSearchKey(live), [live]);
  const savedFilters = savedQuery.data;
  const keywordLists = listsQuery.data;
  const defaultSearch = useMemo(() => {
    if (!signedIn) return SITE_DEFAULT_SEARCH;
    if (!savedFilters || !keywordLists) return null;
    return defaultSearchFromSaved(savedFilters, keywordLists);
  }, [signedIn, savedFilters, keywordLists]);
  const defaultKey = useMemo(
    () => (defaultSearch ? defaultSearchKey(defaultSearch) : null),
    [defaultSearch]
  );

  // Signed in, the slice must also have hydrated: in the render where the saved
  // filters arrive the slice still holds the site defaults, and comparing those
  // would flash the buttons for a frame.
  const failed = signedIn && (savedQuery.isError || listsQuery.isError);
  const ready = !isLoading && defaultKey !== null && (!signedIn || (hydrated && !failed));
  // Auth or the saved default is still loading: the label would be a guess
  // ("Save" before auth knows the reader, "Update" before the default arrives,
  // then "Default search saved"). The button keeps its space, drawn as a
  // skeleton of its own size, until it can say the right thing. A failed load
  // shows it grayed out.
  const settling = !ready && !failed;
  const onDefault = ready && liveKey === defaultKey;
  // Signed in the second button never leaves the row; otherwise it is Reset,
  // shown only off the site defaults.
  const showReset = signedIn || (ready && !saving && !onDefault);
  const resetLabel: ResetLabel = signedIn && onDefault ? 'clear' : 'reset';
  const resetDisabled =
    saving || !ready || (resetLabel === 'clear' && liveKey === SITE_DEFAULT_KEY);

  const label: SaveLabel = saving ? 'saving' : !signedIn ? 'save' : onDefault ? 'saved' : 'update';
  // Every label this reader can see shares one grid cell, so the button keeps
  // the width of the longest and nothing beside it jumps when the label changes.
  const labels: SaveLabel[] = signedIn ? ['update', 'saved', 'saving'] : ['save', 'saving'];

  const justSaved = !saving && result?.kind === 'saved' && result.key === liveKey;
  const saveError =
    !saving && result?.kind === 'error' && result.key === liveKey ? result.message : null;
  const errorText = saveError ?? (signInFailedKey === liveKey ? SIGN_IN_ERROR : null);

  const handleSave = async () => {
    if (!signedIn) {
      setSignInFailedKey(null);
      writePendingDefaultSearch(live);
      trackSignInClick('save_default_search');
      try {
        // The bare path: the Recent URL has no specialty param, so the search
        // rides in sessionStorage instead.
        await loginWithReturnTo(ROUTES.RECENT_JOBS);
      } catch {
        clearPendingDefaultSearch();
        setSignInFailedKey(liveKey);
      }
      return;
    }
    if (!savedFilters || !keywordLists) return;
    await save(live, { current: savedFilters, lists: keywordLists });
  };

  const handleReset = () => {
    const target = resetLabel === 'clear' ? SITE_DEFAULT_SEARCH : defaultSearch;
    if (target) dispatch(resetRecentJobsFilters(toRecentFiltersPatch(target)));
  };

  return (
    <>
      {isEnabled && (
        <ButtonSkeleton loading={settling}>
          <Button
            // Solid: the page's one save action. Reset beside it stays outlined.
            variant="contained"
            disableElevation
            size="small"
            disabled={saving || !ready || onDefault}
            onClick={() => void handleSave()}
            sx={[
              ...(Array.isArray(sx) ? sx : [sx]),
              label === 'saved' && SAVED_SX,
              settling && { visibility: 'hidden' },
            ]}
          >
            <StackedLabels labels={labels} text={SAVE_LABELS} shown={settling ? null : label} />
          </Button>
        </ButtonSkeleton>
      )}
      {showReset && (
        <ButtonSkeleton loading={settling}>
          <Button
            variant="outlined"
            size="small"
            disabled={resetDisabled}
            onClick={handleReset}
            sx={[...(Array.isArray(sx) ? sx : [sx]), settling && { visibility: 'hidden' }]}
          >
            {signedIn ? (
              <StackedLabels
                labels={['reset', 'clear'] as ResetLabel[]}
                text={RESET_LABELS}
                shown={settling ? null : resetLabel}
              />
            ) : (
              RESET_LABELS.reset
            )}
          </Button>
        </ButtonSkeleton>
      )}
      {/* Screen readers only. A save disables the button (solid green),
          which drops its keyboard focus, so a sighted reader sees it turn green
          but a screen reader would hear nothing; this says it. Always mounted, so the
          change is announced. */}
      <Box role="status" sx={VISUALLY_HIDDEN_SX}>
        {justSaved ? 'Default search saved' : ''}
      </Box>
      {errorText && (
        <Box role="alert" sx={ERROR_SX}>
          {errorText}
        </Box>
      )}
    </>
  );
}
