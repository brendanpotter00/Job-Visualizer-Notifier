import Alert from '@mui/material/Alert';
import AlertTitle from '@mui/material/AlertTitle';
import {
  isDiscoveryPending,
  isNameGuessMatch,
  type AlreadyPublicResponse,
  type DiscoveryPendingResponse,
} from '../../features/userCompanies/userCompaniesApi';
import { AlreadyPublicNotice } from './AlreadyPublicNotice';
import { TrackAnywayAction } from './TrackAnywayAction';

interface DiscoveryStatusProps {
  /** The `202` pending body, or the `200` "we already publish this" body. */
  result: DiscoveryPendingResponse | AlreadyPublicResponse;
  /**
   * Re-send this URL with `trackAnyway`, creating the board as its own company after
   * all. Used ONLY on a `matchKind: 'name'` result — the guessed match. Optional so a
   * caller with no mutation to lend can still render the notice; when it is absent (or
   * the match was exact) the already-published branch shows the link alone.
   */
  onTrackAnyway?: (url: string) => void;
}

/**
 * The two add outcomes that are neither a plain success nor a failure.
 *
 * PURELY PRESENTATIONAL — it owns no mutation. `AddCompanyOutcome` decides which
 * outcome a response is and hands the body here; the add mutation itself lives on
 * `MyCompaniesPage`, which needs its in-flight flag to keep the form disabled.
 */
export function DiscoveryStatus({ result, onTrackAnyway }: DiscoveryStatusProps) {
  if (isDiscoveryPending(result)) {
    // One line after the server's own `detail`, and it says where to look — the row
    // below is already narrating the setup, so anything more here is a second copy of
    // it. Flag-free on purpose: "watch it in your list below" is true whether that row
    // shows the four-step checklist or just a "Setting up…" chip, and the two branches
    // this used to have were two ways of saying the same sentence.
    return (
      <Alert severity="info" data-testid="discovery-pending">
        <AlertTitle>Setting this board up</AlertTitle>
        {result.detail} Watch it in your list below.
      </Alert>
    );
  }

  // A company we ALREADY PUBLISH. Only a guessed NAME match gets a way out; an exact board
  // match is terminal. The full reason is on `AlreadyPublicMatchKind`.
  // The mutation is still the parent's; this only renders the button.
  const guessed = isNameGuessMatch(result);
  return (
    <AlreadyPublicNotice
      result={result}
      action={
        guessed && onTrackAnyway ? (
          <TrackAnywayAction onClick={() => onTrackAnyway(result.finalUrl)} />
        ) : undefined
      }
    />
  );
}
