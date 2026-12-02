import { usePrefersReducedMotion } from '../pages/LandingPage/usePrefersReducedMotion';

/**
 * The `animation` prop for an MUI `Skeleton`: the default pulse, or none for a
 * reader who asked the OS for reduced motion.
 *
 * A prop rather than a `@media (prefers-reduced-motion)` sx rule so a test can
 * read the choice (jsdom does not evaluate media queries in CSS).
 */
export function useSkeletonAnimation(): 'pulse' | false {
  return usePrefersReducedMotion() ? false : 'pulse';
}
