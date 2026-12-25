import Box from '@mui/material/Box';
import Button from '@mui/material/Button';
import Typography from '@mui/material/Typography';

interface TrackAnywayActionProps {
  onClick: () => void;
}

/**
 * The way out from a GUESSED "we already publish this" notice: tell us it is not the
 * same company, and add it anyway.
 *
 * Only a guessed NAME match offers this; an exact board match is terminal. See
 * `AlreadyPublicMatchKind`. The copy corrects our guess; it must not invite a duplicate.
 *
 * DELIBERATELY SECONDARY still. A plain text button, never `variant="contained"`, under
 * the notice's link rather than beside it: the link is the answer for most people who see
 * this, and this is the minority correction.
 *
 * It owns no mutation. `DiscoveryStatus` renders it and its parent holds the mutation;
 * giving this a third would mean a click here resolving into state neither of them
 * renders.
 */
export function TrackAnywayAction({ onClick }: TrackAnywayActionProps) {
  return (
    <Box sx={{ mt: 1 }}>
      <Button size="small" onClick={onClick} data-testid="track-anyway-button">
        This isn&apos;t the same company
      </Button>
      <Typography variant="caption" sx={{ display: 'block', color: 'text.secondary' }}>
        We matched the name in the web address. If we got that wrong, we&apos;ll set this
        board up as its own company.
      </Typography>
    </Box>
  );
}
