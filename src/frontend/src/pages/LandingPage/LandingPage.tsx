import { Box } from '@mui/material';
import { LANDING_CONTENT } from './content';
import { LandingSeo } from './seo/LandingSeo';
import { GravityPrototype } from './prototypes/GravityPrototype/GravityPrototype';

/**
 * The marketing landing page (docs/implementations/landingPagePrototypes/PLAN.md).
 * Mounted OUTSIDE RootLayout so it renders full-bleed like a real landing page
 * rather than inside the app's drawer/appbar chrome.
 *
 * `LandingSeo` renders here so the title, canonical and JSON-LD exist before the lazy
 * scene loads.
 *
 * The 100dvh column with the inner scroller is load-bearing, not leftover
 * framing: `LandingHeader` is `position: sticky` against the nearest scrolling
 * ancestor, and its scroll-state IntersectionObserver deliberately passes no
 * `root` so it is clipped by that same overflow ancestor. Flattening this to a
 * document-level scroll would change how the header behaves.
 */
export function LandingPage() {
  return (
    <Box
      sx={{
        height: '100dvh',
        display: 'flex',
        flexDirection: 'column',
        overflow: 'hidden',
        bgcolor: 'background.default',
      }}
    >
      <LandingSeo content={LANDING_CONTENT} />
      <Box sx={{ flex: 1, overflowY: 'auto' }}>
        <GravityPrototype content={LANDING_CONTENT} />
      </Box>
    </Box>
  );
}
