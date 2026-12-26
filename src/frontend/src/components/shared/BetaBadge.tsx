import { TextBadge } from './TextBadge';

/**
 * "BETA" beside a page heading.
 *
 * A thin wrapper so callers name the concept. All styling lives in {@link TextBadge}.
 */
export function BetaBadge() {
  return <TextBadge label="Beta" />;
}
