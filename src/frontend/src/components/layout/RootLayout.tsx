import { Suspense, useState, useEffect } from 'react';
import { styled, useTheme } from '@mui/material/styles';
import Box from '@mui/material/Box';
import useMediaQuery from '@mui/material/useMediaQuery';
import { Outlet } from 'react-router-dom';
import { GlobalAppBar } from './GlobalAppBar';
import { NavigationDrawer } from './NavigationDrawer';
import { AppFooter } from './AppFooter';
import { PageSkeleton } from '../shared/Skeletons';
import { LoadingState } from '../shared/LoadingIndicator';
import { OnboardingGate } from '../onboarding/OnboardingGate';
import { useOnboardingHold } from '../onboarding/useOnboardingHold';
import { onJobsPageLoaded } from '../../app/jobsPage';

const DRAWER_WIDTH = 240;
export const MINI_DRAWER_WIDTH = 65; // Match NavigationDrawer's calculated width

/**
 * Drawer header spacer to push content below app bar
 */
const DrawerHeader = styled('div')(({ theme }) => ({
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'flex-end',
  padding: theme.spacing(0, 1),
  ...theme.mixins.toolbar,
}));

/**
 * The routed page, or a skeleton while its file loads.
 *
 * React keeps a skeleton up for at least 300 ms when a lazy page's arrival is the only news. It does
 * not hold back an ordinary state update, so the jobs page makes one when its file is in. This is its
 * own component so that it mounts with the skeleton, after the onboarding hold.
 */
function PageOutlet() {
  const [, setJobsPageLoaded] = useState(false);
  useEffect(() => onJobsPageLoaded(() => setJobsPageLoaded(true)), []);

  return (
    <Suspense fallback={<PageSkeleton />}>
      <Outlet />
    </Suspense>
  );
}

/**
 * Root layout component for the entire application
 *
 * Features:
 * - Global app bar with drawer toggle
 * - Responsive navigation drawer (persistent on desktop, temporary on mobile)
 * - Main content area for page rendering via Outlet
 * - Global footer
 * - Holds everything behind a full-page loading screen while a signed-in
 *   reader's first-sign-in questions may be about to open
 *   (`useOnboardingHold`), so a brand-new account goes from the sign-in
 *   loading screen straight to the questions and never sees a page load
 *   first. It is the same screen `HomeRoute` shows while a sign-in completes.
 *
 * State Management:
 * - Drawer state managed locally (no persistence)
 * - Open by default on desktop, closed on mobile
 * - Mobile: <900px (md breakpoint)
 *
 * @returns Root layout with drawer navigation
 */
export function RootLayout() {
  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down('md'));

  // Drawer state: open by default on desktop, closed on mobile
  // No persistence - resets on page refresh
  const [drawerOpen, setDrawerOpen] = useState(!isMobile);

  // Auto-sync drawer state with the viewport breakpoint. `isMobile` is an
  // external subscription (MUI's useMediaQuery wraps matchMedia), so mirroring
  // it into local state via an effect is the recommended pattern here. A
  // useSyncExternalStore rewrite against matchMedia would be net-neutral for
  // behavior and adds visual-regression risk around drawer-width transitions,
  // so we keep the disable. See src/frontend/AGENTS.md "Frontend Foundations"
  // for the authoritative eslint-disable justification list.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- intentional external-sync pattern; see block comment above
    setDrawerOpen(!isMobile);
  }, [isMobile]);

  const handleDrawerToggle = () => {
    setDrawerOpen(!drawerOpen);
  };

  const handleDrawerClose = () => {
    setDrawerOpen(false);
  };

  const holdForOnboarding = useOnboardingHold();
  if (holdForOnboarding) {
    return <LoadingState fullPage />;
  }

  return (
    <Box sx={{ display: 'flex', minHeight: '100vh', flexDirection: 'column' }}>
      <GlobalAppBar open={drawerOpen} onDrawerToggle={handleDrawerToggle} />
      <NavigationDrawer
        open={drawerOpen}
        onClose={handleDrawerClose}
        drawerWidth={DRAWER_WIDTH}
        isMobile={isMobile}
      />
      <Box
        component="main"
        sx={{
          flexGrow: 1,
          display: 'flex',
          flexDirection: 'column',
          // 💡 Permanent drawer: account for full vs mini width
          // Temporary (mobile): no margin, drawer just overlays
          ml: !isMobile ? (drawerOpen ? `${DRAWER_WIDTH}px` : `${MINI_DRAWER_WIDTH}px`) : 0,

          transition: theme.transitions.create('margin', {
            easing: theme.transitions.easing.sharp,
            duration: theme.transitions.duration.leavingScreen,
          }),
        }}
      >
        <DrawerHeader />
        {/* `flex: 1` already sized this box to "viewport minus toolbar minus footer",
            but only as a USED height — its computed `height` stays `auto`, so a page
            asking for `minHeight: 100%` resolved against nothing and collapsed back to
            its content. `display: flex` + `column` hands that same measured height down
            as flex space instead, which is how `MyCompaniesPage` lets its empty state
            centre in the leftover room. Pages that don't opt in are unaffected: a lone
            child of a column flex container still stretches to full width and keeps its
            natural height, because nothing here sets `flexGrow` on it. */}
        <Box sx={{ flex: 1, display: 'flex', flexDirection: 'column' }}>
          <PageOutlet />
        </Box>
        {/* First-sign-in questions (full screen) and their "Saved filters" toast.
            Here, not around the routes, so `/` and `/pricing` (outside this
            layout) never show them. */}
        <OnboardingGate />
        <AppFooter />
      </Box>
    </Box>
  );
}
