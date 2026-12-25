import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render } from '@testing-library/react';
import { useInfiniteScroll } from '../../hooks/useInfiniteScroll';

type Entries = { isIntersecting: boolean }[];

function List(props: { hasMore: boolean; isLoadingMore: boolean; onLoadMore: () => void }) {
  const { sentinelRef } = useInfiniteScroll(props);
  return <div ref={sentinelRef} />;
}

describe('useInfiniteScroll', () => {
  const original = global.IntersectionObserver;
  let scrollTo: ((entries: Entries) => void) | null = null;

  beforeEach(() => {
    scrollTo = null;
    global.IntersectionObserver = class {
      constructor(callback: (entries: Entries) => void) {
        scrollTo = callback;
      }
      observe() {}
      disconnect() {}
    } as unknown as typeof IntersectionObserver;
  });

  afterEach(() => {
    global.IntersectionObserver = original;
  });

  it('loads more when the end of the list scrolls into view, and not before', () => {
    const onLoadMore = vi.fn();
    render(<List hasMore isLoadingMore={false} onLoadMore={onLoadMore} />);

    scrollTo?.([{ isIntersecting: false }]);
    expect(onLoadMore).not.toHaveBeenCalled();

    scrollTo?.([{ isIntersecting: true }]);
    expect(onLoadMore).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['nothing is left to load', { hasMore: false, isLoadingMore: false }],
    ['a page is already loading', { hasMore: true, isLoadingMore: true }],
  ])('does not watch the end of the list when %s', (_when, state) => {
    render(<List {...state} onLoadMore={vi.fn()} />);
    expect(scrollTo).toBeNull();
  });
});
