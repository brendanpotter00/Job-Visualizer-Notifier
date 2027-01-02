// The pages only the local stack has: signing in as an invented person, and reading
// the mail the app "sent". A dev-server plugin, so a production build never runs it.
import fs from 'node:fs';
import path from 'node:path';
import type { Plugin } from 'vite';
import { forward } from './vercel_functions';

interface Options {
  backend: string;
  internalKey: string;
  /** The made-up domain the app believes it signs in at. */
  signInHost: string;
  /** Where stack_app.py writes mail. */
  outbox: string;
}

const MINE = new Set(['127.0.0.1', 'localhost']);

export function localPages({ backend, internalKey, signInHost, outbox }: Options): Plugin {
  return {
    name: 'local-pages',
    apply: 'serve',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const url = new URL(req.url ?? '/', 'http://local');
        if (!/^\/(api\/)?__local(\/|$)/.test(url.pathname)) return next();
        // A page elsewhere can point its own name at 127.0.0.1; see stack_app.py.
        if (!MINE.has((req.headers.host ?? '').replace(/:\d+$/, ''))) {
          return void res.writeHead(403).end('only for this machine');
        }
        if (url.pathname.startsWith('/api/__local/token/')) {
          return void forward(backend + url.pathname, req, res, { 'X-Internal-Key': internalKey });
        }
        const html = (body: string) =>
          res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }).end(body);
        if (url.pathname === '/__local') return void html(signInPage());
        if (url.pathname === '/__local/outbox') return void html(outboxPage(outbox));
        const mail = /^\/__local\/outbox\/([\w-]+\.(html|txt))$/.exec(url.pathname);
        if (mail && fs.existsSync(path.join(outbox, mail[1]))) {
          const body = fs.readFileSync(path.join(outbox, mail[1]), 'utf8');
          if (mail[2] === 'html') return void html(body);
          return void res.writeHead(200, { 'Content-Type': 'text/plain; charset=utf-8' }).end(body);
        }
        res.writeHead(404).end();
      });
    },
    transformIndexHtml: () => [
      { tag: 'script', children: inPage(signInHost), injectTo: 'head-prepend' },
    ],
  };
}

/** Runs before the app: marks the title, and sends the app's own Sign in button here. */
const inPage = (signInHost: string): string => `{
  const title = Object.getOwnPropertyDescriptor(Document.prototype, 'title');
  Object.defineProperty(document, 'title', {
    get: () => title.get.call(document),
    set: (text) => title.set.call(document, '[local] ' + text.replace(/^\\[local\\] /, '')),
  });
  addEventListener('DOMContentLoaded', () => { document.title = document.title; });
  window.navigation?.addEventListener('navigate', (event) => {
    if (new URL(event.destination.url).hostname !== ${JSON.stringify(signInHost)}) return;
    event.preventDefault();
    location.assign('/__local?to=' + encodeURIComponent(location.pathname + location.search));
  });
}`;

const page = (title: string, body: string): string => `<!doctype html>
<meta charset="utf-8"><title>[local] ${title}</title>
<body style="font:16px/1.5 system-ui;max-width:32rem;margin:4rem auto;padding:0 1rem">
<h1 style="font-size:1.3rem">${title}</h1>${body}`;

const signInPage = (): string =>
  page(
    'Sign in',
    `<p>Invented people, in this copy's own database.</p>
<div style="display:grid;gap:.75rem">
<button data-as="user">Normal user</button>
<button data-as="admin">Admin</button>
<button data-as="pro">Pro user</button>
<button data-as="new">Brand-new account (goes through onboarding)</button>
<button data-as="again">The last new account, again</button>
<button data-as="">Signed out</button>
</div>
<p><a href="/__local/outbox">Mail the app sent</a></p>
<p id="error" role="alert"></p>
<script>
const wanted = new URLSearchParams(location.search);
const to = wanted.get('to') ?? '';
async function enter(as) {
  localStorage.clear();
  if (as) {
    const answer = await fetch('/api/__local/token/' + as);
    if (!answer.ok) {
      document.getElementById('error').textContent = 'No token: ' + answer.status + ' ' + (await answer.text());
      return;
    }
    localStorage.setItem('jvn.googleCredential.v1', (await answer.json()).token);
  }
  location.replace(/^\\/(?!\\/)/.test(to) ? to : '/jobs');
}
for (const button of document.querySelectorAll('button')) button.onclick = () => enter(button.dataset.as);
if (wanted.has('as')) enter(wanted.get('as'));
</script>`
  );

interface Mail {
  to: string;
  subject: string;
}

const escape = (text: string): string => text.replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);

function outboxPage(outbox: string): string {
  const mails = fs.existsSync(outbox)
    ? fs
        .readdirSync(outbox)
        .filter((file) => file.endsWith('.json'))
        .sort()
        .reverse()
    : [];
  const rows = mails.map((file) => {
    const mail = JSON.parse(fs.readFileSync(path.join(outbox, file), 'utf8')) as Mail;
    const name = file.replace(/\.json$/, '');
    return `<li><a href="/__local/outbox/${name}.html">${escape(mail.subject)}</a> (<a href="/__local/outbox/${name}.txt">plain text</a>)<br>to ${escape(mail.to)}, ${name}`;
  });
  return page(
    'Mail the app sent',
    rows.length ? `<ul>${rows.join('')}</ul>` : '<p>None yet: <code>./local run digest</code></p>'
  );
}
