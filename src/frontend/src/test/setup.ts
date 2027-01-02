import '@testing-library/jest-dom';
import { expect, afterEach, vi } from 'vitest';
import { cleanup, configure } from '@testing-library/react';
import * as matchers from '@testing-library/jest-dom/matchers';

// Stub out PostHog SDK so tests run without a real API key and without
// network calls. Individual test files can override specific methods via vi.mocked().
vi.mock('posthog-js', () => ({
  default: {
    init: vi.fn(),
    capture: vi.fn(),
    identify: vi.fn(),
    reset: vi.fn(),
    register: vi.fn(),
    get_session_id: vi.fn(() => ''),
    opt_in_capturing: vi.fn(),
    opt_out_capturing: vi.fn(),
    set_config: vi.fn(),
    startSessionRecording: vi.fn(),
    get_explicit_consent_status: vi.fn(() => 'pending'),
    has_opted_in_capturing: vi.fn(() => false),
    has_opted_out_capturing: vi.fn(() => false),
  },
}));

vi.mock('@posthog/react', () => ({
  PostHogProvider: vi.fn(({ children }: { children: unknown }) => children),
  usePostHog: () => ({
    capture: vi.fn(),
    identify: vi.fn(),
    reset: vi.fn(),
  }),
}));

expect.extend(matchers);

// findBy* and waitFor give up after 1s by default, which a busy machine misses on
// a page's first render. A passing test never waits this long.
configure({ asyncUtilTimeout: 15000 });

// jsdom does not implement IntersectionObserver. Provide a no-op default so any
// component using infinite scroll (e.g. RecentJobsList, CuratedCompaniesGrid) can
// render without crashing. Tests that need to drive the observer reassign
// `global.IntersectionObserver` with a capturing mock.
if (!('IntersectionObserver' in globalThis)) {
  class NoopIntersectionObserver {
    observe = vi.fn();
    unobserve = vi.fn();
    disconnect = vi.fn();
    takeRecords = vi.fn(() => []);
    root = null;
    rootMargin = '';
    thresholds = [];
  }
  globalThis.IntersectionObserver =
    NoopIntersectionObserver as unknown as typeof IntersectionObserver;
}

// jsdom runs all animation frames from one interval. If a frame is asked for while a
// test has fake timers on, that interval is a fake one, and no later test in the file
// gets a frame: a store then never tells the page about its data. Cancelling what is
// left makes the next request start a real interval. Some files run without jsdom.
const { requestAnimationFrame, cancelAnimationFrame } = globalThis;
let cancelled = 0;

function cancelFrames(): void {
  if (!requestAnimationFrame) return;
  const newest = requestAnimationFrame(() => {});
  while (cancelled < newest) cancelAnimationFrame((cancelled += 1));
}

afterEach(() => {
  cleanup();
  cancelFrames();
});
