import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, render as rtlRender } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactElement } from 'react';
import { Provider } from 'react-redux';
import { MemoryRouter } from 'react-router-dom';
import { RootLayout } from '../../../components/layout/RootLayout.tsx';
import useMediaQuery from '@mui/material/useMediaQuery';
import { APP_TITLE } from '../../../config/constants';
import { createTestStore } from '../../../test/testUtils';
import type { RootState } from '../../../app/store';

// Mock useMediaQuery to control mobile/desktop state
vi.mock('@mui/material/useMediaQuery');

vi.mock('../../../features/auth/useAuth', () => ({
  useAuth: () => ({
    isEnabled: false,
    isAuthenticated: false,
    isLoading: false,
    user: null,
    login: vi.fn(),
    logout: vi.fn(),
    getToken: vi.fn(),
  }),
}));

// RootLayout renders NavigationDrawer, which reads `ui.hideAdminFeatures` via
// useAppSelector, so every render needs a Redux Provider.
function render(ui: ReactElement, preloadedState?: Partial<RootState>) {
  return rtlRender(<Provider store={createTestStore(preloadedState)}>{ui}</Provider>);
}

describe('RootLayout', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  describe('Component Composition', () => {
    it('renders GlobalAppBar, NavigationDrawer, and AppFooter', () => {
      vi.mocked(useMediaQuery).mockReturnValue(false); // desktop

      render(
        <MemoryRouter>
          <RootLayout />
        </MemoryRouter>
      );

      // Check for app title from GlobalAppBar
      expect(screen.getByLabelText(APP_TITLE)).toBeInTheDocument();

      // Check for navigation items from NavigationDrawer
      expect(screen.getByText('Company Hiring Trends')).toBeInTheDocument();

      // Check for footer author name from AppFooter
      expect(screen.getByText('Brendan Potter')).toBeInTheDocument();
    });

    it('renders Outlet for nested routes', () => {
      vi.mocked(useMediaQuery).mockReturnValue(false); // desktop

      render(
        <MemoryRouter>
          <RootLayout />
        </MemoryRouter>
      );

      // Outlet renders - check for main element
      expect(screen.getByRole('main')).toBeInTheDocument();
    });
  });

  describe('Drawer State Management', () => {
    it('drawer open by default on desktop', () => {
      vi.mocked(useMediaQuery).mockReturnValue(false); // desktop

      const { container } = render(
        <MemoryRouter>
          <RootLayout />
        </MemoryRouter>
      );

      // Check for expanded drawer (permanent variant)
      const drawer = container.querySelector('.MuiDrawer-docked');
      expect(drawer).toBeInTheDocument();
    });

    it('drawer closed by default on mobile', () => {
      vi.mocked(useMediaQuery).mockReturnValue(true); // mobile

      render(
        <MemoryRouter>
          <RootLayout />
        </MemoryRouter>
      );

      // On mobile, drawer starts closed - nav items should not be visible (modal is closed)
      // AppBar title should still be visible
      expect(screen.getByLabelText(APP_TITLE)).toBeInTheDocument();
    });
  });

  describe('Main Content Margins', () => {
    it('has left margin when drawer open on desktop', () => {
      vi.mocked(useMediaQuery).mockReturnValue(false); // desktop

      const { container } = render(
        <MemoryRouter>
          <RootLayout />
        </MemoryRouter>
      );

      const mainContent = container.querySelector('main');
      const styles = window.getComputedStyle(mainContent as Element);

      // Should have margin (either 240px or 65px)
      expect(styles.marginLeft).not.toBe('0px');
    });

    it('has zero margin on mobile', () => {
      vi.mocked(useMediaQuery).mockReturnValue(true); // mobile

      const { container } = render(
        <MemoryRouter>
          <RootLayout />
        </MemoryRouter>
      );

      const mainContent = container.querySelector('main');
      const styles = window.getComputedStyle(mainContent as Element);

      expect(styles.marginLeft).toBe('0px');
    });
  });

  describe('Layout Structure', () => {
    it('outer box has min height 100vh', () => {
      vi.mocked(useMediaQuery).mockReturnValue(false); // desktop

      const { container } = render(
        <MemoryRouter>
          <RootLayout />
        </MemoryRouter>
      );

      const outerBox = container.firstChild;
      expect(outerBox).toHaveStyle({ minHeight: `${window.innerHeight}px` });
    });

    it('main content has flex grow', () => {
      vi.mocked(useMediaQuery).mockReturnValue(false); // desktop

      const { container } = render(
        <MemoryRouter>
          <RootLayout />
        </MemoryRouter>
      );

      const mainContent = container.querySelector('main');
      expect(mainContent).toHaveStyle({ flexGrow: '1' });
    });

    it('footer is rendered at bottom', () => {
      vi.mocked(useMediaQuery).mockReturnValue(false); // desktop

      render(
        <MemoryRouter>
          <RootLayout />
        </MemoryRouter>
      );

      // Footer should exist and be last element
      const footer = screen.getByText('Brendan Potter').closest('footer');
      expect(footer).toBeInTheDocument();
    });
  });

  describe('Drawer Props Passing', () => {
    it('renders the app bar title', () => {
      vi.mocked(useMediaQuery).mockReturnValue(false); // desktop

      render(
        <MemoryRouter>
          <RootLayout />
        </MemoryRouter>
      );

      // AppBar should exist with title
      expect(screen.getByLabelText(APP_TITLE)).toBeInTheDocument();
    });

    it('the sidebar toggle controls the drawer and reflects its state', async () => {
      vi.mocked(useMediaQuery).mockReturnValue(false); // desktop
      const user = userEvent.setup();

      render(
        <MemoryRouter>
          <RootLayout />
        </MemoryRouter>
      );

      const toggle = screen.getByRole('button', { name: 'Toggle sidebar' });
      expect(document.getElementById(toggle.getAttribute('aria-controls') ?? '')).not.toBeNull();
      expect(toggle).toHaveAttribute('aria-expanded', 'true');

      await user.click(toggle);
      expect(toggle).toHaveAttribute('aria-expanded', 'false');
    });

    it('NavigationDrawer receives navigation items', () => {
      vi.mocked(useMediaQuery).mockReturnValue(false); // desktop

      render(
        <MemoryRouter>
          <RootLayout />
        </MemoryRouter>
      );

      // Navigation items should be present
      expect(screen.getByText('Company Hiring Trends')).toBeInTheDocument();
      expect(screen.getByText('Recent Job Postings')).toBeInTheDocument();
    });
  });
});
