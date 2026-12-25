import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen, within } from '@testing-library/react';
import { renderWithProviders } from '../../../test/testUtils';
import { FlippingCard } from '../../../pages/LandingPage/sections/FlippingCard';
import type { Job } from '../../../types';
import { makeLandingJob } from './landingJobFixtures';

/** Mirrors FlippingCard's own constant. */
const INTERVAL_MS = 4500;

const [A, B, C, D] = [1, 2, 3, 4].map((n) => makeLandingJob(n, { company: 'ramp', hoursAgo: n }));

function cardFor(jobs: Job[]) {
  return <FlippingCard jobs={jobs} caption="Last 24 hours" testId="slot" />;
}

function advance(ms: number) {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

/** Every mounted card except the hidden height sizers, as [title, role]. */
function cards(): [string | null | undefined, string | undefined][] {
  return [
    ...screen
      .getByTestId('slot')
      .querySelectorAll<HTMLElement>('[data-flip-role]:not([data-flip-role="sizer"])'),
  ].map((card) => [card.querySelector('h3')?.textContent, card.dataset.flipRole]);
}

function cardByRole(role: 'active' | 'leaving'): HTMLElement {
  const card = screen.getByTestId('slot').querySelector<HTMLElement>(`[data-flip-role="${role}"]`);
  if (!card) throw new Error(`no ${role} card`);
  return card;
}

/**
 * jsdom runs no CSS animations, so the end of the fade is sent by hand. It also
 * has no `AnimationEvent`, which can make React listen for the prefixed name.
 */
function endFade() {
  const card = cardByRole('leaving');
  for (const name of ['animationend', 'webkitAnimationEnd']) {
    fireEvent(card, new Event(name, { bubbles: true }));
  }
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('FlippingCard crossfade', () => {
  it('shows the first card without a fade', () => {
    renderWithProviders(cardFor([A, B, C]));

    expect(cards()).toEqual([[A.title, 'active']]);
    expect(getComputedStyle(cardByRole('active')).animation).not.toContain('ms');
  });

  it('fades both cards for 300ms on a flip, then drops the old one', () => {
    renderWithProviders(cardFor([A, B, C]));
    advance(INTERVAL_MS);

    expect(cards()).toEqual([
      [A.title, 'leaving'],
      [B.title, 'active'],
    ]);
    const fadingIn = getComputedStyle(cardByRole('active')).animation;
    const fadingOut = getComputedStyle(cardByRole('leaving')).animation;
    expect(fadingIn).toContain('300ms ease-out');
    expect(fadingOut).toContain('300ms ease-out');
    expect(fadingIn).not.toBe(fadingOut);

    endFade();
    expect(cards()).toEqual([[B.title, 'active']]);
  });

  it('hides the old card from the keyboard and screen readers as soon as the flip starts', () => {
    renderWithProviders(cardFor([A, B, C]));
    advance(INTERVAL_MS);

    expect(cardByRole('leaving')).toHaveAttribute('inert');
    expect(cardByRole('leaving')).toHaveAttribute('aria-hidden', 'true');
    expect(cardByRole('active')).not.toHaveAttribute('inert');

    const slot = within(screen.getByTestId('slot'));
    expect(slot.getByRole('heading', { level: 3 })).toHaveTextContent(B.title);
    expect(slot.getByRole('link', { name: /apply/i })).toHaveAttribute('href', B.url);
  });

  it('shows one card and stops flipping when the pool shrinks to one job', () => {
    const { rerender } = renderWithProviders(cardFor([A, B, C]));
    advance(INTERVAL_MS);
    endFade();

    rerender(cardFor([A]));
    expect(cards()).toEqual([
      [B.title, 'leaving'],
      [A.title, 'active'],
    ]);

    endFade();
    advance(INTERVAL_MS * 3);
    expect(cards()).toEqual([[A.title, 'active']]);
  });

  it('fades out the job that was on screen when the pool changes, even mid-fade', () => {
    const { rerender } = renderWithProviders(cardFor([A, B, C]));
    advance(INTERVAL_MS);

    // Same position, new pool: B was on show, so B leaves. A, one place back in
    // the new pool, must not come back.
    rerender(cardFor([A, D, B]));
    expect(cards()).toEqual([
      [B.title, 'leaving'],
      [D.title, 'active'],
    ]);

    endFade();
    expect(cards()).toEqual([[D.title, 'active']]);
  });

  it('brings a card back when the flip returns to it before it is gone', () => {
    renderWithProviders(cardFor([A, B]));
    advance(INTERVAL_MS);
    advance(INTERVAL_MS);

    expect(cards()).toEqual([
      [B.title, 'leaving'],
      [A.title, 'active'],
    ]);
    expect(cardByRole('active')).not.toHaveAttribute('inert');
  });

  it('never flips or fades under reduced motion', () => {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: true,
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    renderWithProviders(cardFor([A, B, C]));
    advance(INTERVAL_MS * 5);

    const slot = within(screen.getByTestId('slot'));
    expect(slot.getByRole('heading', { level: 3 })).toHaveTextContent(A.title);
    expect(cards()).toEqual([]);
  });
});
