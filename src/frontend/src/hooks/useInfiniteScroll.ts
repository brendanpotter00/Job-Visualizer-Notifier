import { useEffect, useRef } from 'react';

export interface UseInfiniteScrollOptions {
  hasMore: boolean;

  isLoadingMore: boolean;

  /**
   * Callback to trigger when sentinel becomes visible
   */
  onLoadMore: () => void;

  /**
   * Root margin for IntersectionObserver (default: '200px')
   * Positive values trigger loading before element becomes visible
   */
  rootMargin?: string;

  /**
   * Threshold for IntersectionObserver (default: 0.1)
   * 0.1 = trigger when 10% of element is visible
   */
  threshold?: number;
}

export interface UseInfiniteScrollReturn {
  sentinelRef: React.RefObject<HTMLDivElement | null>;
}

/**
 * Custom hook for implementing infinite scrolling using IntersectionObserver
 *
 * This hook manages an IntersectionObserver that watches a sentinel element.
 * When the sentinel becomes visible (with optional prefetch margin), it triggers
 * the onLoadMore callback to load the next batch of items.
 *
 * @example
 * ```tsx
 * const { sentinelRef } = useInfiniteScroll({
 *   hasMore: displayedCount < totalCount,
 *   isLoadingMore,
 *   onLoadMore: () => loadNextBatch(),
 *   rootMargin: '200px',
 *   threshold: 0.1,
 * });
 *
 * return (
 *   <>
 *     {items.map(item => <Item key={item.id} {...item} />)}
 *     {hasMore && <div ref={sentinelRef} />}
 *   </>
 * );
 * ```
 */
export function useInfiniteScroll(options: UseInfiniteScrollOptions): UseInfiniteScrollReturn {
  const sentinelRef = useRef<HTMLDivElement>(null);
  const { hasMore, isLoadingMore, onLoadMore, rootMargin = '200px', threshold = 0.1 } = options;

  useEffect(() => {
    const sentinel = sentinelRef.current;

    if (!sentinel || !hasMore || isLoadingMore) {
      return;
    }

    const observer = new IntersectionObserver(
      (entries) => {
        if (entries[0].isIntersecting) {
          onLoadMore();
        }
      },
      {
        rootMargin,
        threshold,
      }
    );

    observer.observe(sentinel);

    return () => {
      observer.disconnect();
    };
  }, [hasMore, isLoadingMore, onLoadMore, rootMargin, threshold]);

  return { sentinelRef };
}
