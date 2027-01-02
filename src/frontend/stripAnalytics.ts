import type { Plugin } from 'vite';

/**
 * Takes the Google Analytics tag out of index.html, in dev servers only. It is
 * production's own tag, so a local page view would count as a visitor.
 */
export function stripAnalytics(): Plugin {
  return {
    name: 'strip-analytics',
    apply: 'serve',
    transformIndexHtml: {
      order: 'pre',
      handler: (html) => {
        const stripped = html.replace(
          /<script[^>]*googletagmanager\.com[^>]*><\/script>\s*<script>[\s\S]*?<\/script>/,
          ''
        );
        // Someone rewrote the tag: better no page than one that reports visitors.
        if (/googletagmanager|gtag\(/.test(stripped)) {
          throw new Error('stripAnalytics: the analytics tag in index.html changed shape');
        }
        return stripped;
      },
    },
  };
}
