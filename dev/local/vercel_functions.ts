// Serves the repo's Vercel side from a Vite dev server: the real functions in `api/`,
// reached through the rewrites and redirects of vercel.json. A route or parameter that
// a proxy does not let through fails here the way it would fail on the live site.
//
// Not covered: Vercel's own runtime, caching and headers.
import fs from 'node:fs';
import type { IncomingMessage, ServerResponse } from 'node:http';
import path from 'node:path';
import type { Plugin, ViteDevServer } from 'vite';

export interface VercelConfig {
  rewrites: { source: string; destination: string }[];
  routes?: { src?: string; status?: number; headers?: Record<string, string> }[];
}

export type Target =
  | { kind: 'function'; name: string; query: Record<string, string> }
  | { kind: 'redirect'; status: number; location: string }
  /** An outside address of ours: the backend that the live site runs on. */
  | { kind: 'backend'; path: string }
  /** An outside address of somebody else's, such as analytics. */
  | { kind: 'elsewhere' }
  | { kind: 'page' }
  | { kind: 'missing' };

const PRODUCTION_BACKEND = /\.railway\.app$/;

/** Where Vercel would send `pathname`. `functions` are the names of the files in `api/`. */
export function resolve(pathname: string, config: VercelConfig, functions: string[]): Target {
  for (const route of config.routes ?? []) {
    const location = route.headers?.Location;
    if (route.src && route.status && location && new RegExp(`^${route.src}$`).test(pathname)) {
      return { kind: 'redirect', status: route.status, location };
    }
  }
  if (pathname === '/') return { kind: 'page' };
  const exact = functions.find((name) => pathname === `/api/${name}`);
  if (exact) return { kind: 'function', name: exact, query: {} };

  for (const { source, destination } of config.rewrites) {
    const match = matcher(source).exec(pathname);
    if (!match) continue;
    const filled = destination.replace(/:([a-z]+)/g, (whole, name: string) =>
      match.groups && name in match.groups ? encodeURIComponent(match.groups[name]) : whole
    );
    if (filled === '/index.html') return { kind: 'page' };
    if (!filled.startsWith('/')) {
      const url = new URL(filled);
      return PRODUCTION_BACKEND.test(url.hostname)
        ? { kind: 'backend', path: url.pathname }
        : { kind: 'elsewhere' };
    }
    const url = new URL(filled, 'http://local');
    const query = Object.fromEntries(url.searchParams);
    // Vercel decodes the path once before a function sees it.
    for (const name in query) query[name] = decodeURIComponent(query[name]);
    return { kind: 'function', name: url.pathname.slice('/api/'.length), query };
  }
  return { kind: 'missing' };
}

/** `/c/:token` and `/api/jobs/:path(.*)`, the two forms vercel.json uses. */
function matcher(source: string): RegExp {
  const pattern = source.replace(
    /:([a-z]+)(?:\((.*?)\))?/g,
    (_, name: string, inner?: string) => `(?<${name}>${inner ?? '[^/]+'})`
  );
  return new RegExp(`^${pattern}$`);
}

export function vercelFunctions({ repo, backend }: { repo: string; backend: string }): Plugin {
  return {
    name: 'vercel-functions',
    apply: 'serve',
    configureServer(server) {
      // What api/_utils/backendUrl.ts reads for a request to this machine.
      process.env.LOCAL_BACKEND_URL = backend;

      server.middlewares.use((req, res, next) => {
        const url = new URL(req.url ?? '/', 'http://local');
        // Read every time, so that an edit counts at once.
        const config = JSON.parse(
          fs.readFileSync(path.join(repo, 'vercel.json'), 'utf8')
        ) as VercelConfig;
        const functions = fs
          .readdirSync(path.join(repo, 'api'))
          .filter((file) => file.endsWith('.ts'))
          .map((file) => file.slice(0, -'.ts'.length));
        const target = resolve(url.pathname, config, functions);
        switch (target.kind) {
          case 'function':
            return void run(server, repo, target, url, req, res);
          case 'backend':
            return void forward(`${backend}${target.path}${url.search}`, req, res);
          case 'redirect':
            return void res.writeHead(target.status, { Location: target.location }).end();
          case 'elsewhere':
            return void res.writeHead(204).end();
          case 'missing':
            // Vite would answer any other path with the app. What is left to it are its own
            // modules (/src/main.tsx, /@vite/client) and the files in public/.
            if (!url.pathname.startsWith('/@') && !path.extname(url.pathname)) {
              return void res
                .writeHead(404, { 'Content-Type': 'text/plain' })
                .end(`404: no rewrite in vercel.json matches ${url.pathname}\n`);
            }
        }
        next();
      });
    },
  };
}

async function run(
  server: ViteDevServer,
  repo: string,
  target: Extract<Target, { kind: 'function' }>,
  url: URL,
  req: IncomingMessage,
  res: ServerResponse
): Promise<void> {
  try {
    const query: Record<string, string | string[]> = {};
    for (const name of new Set(url.searchParams.keys())) {
      const values = url.searchParams.getAll(name);
      query[name] = values.length > 1 ? values : values[0];
    }
    const request = Object.assign(req, {
      query: { ...query, ...target.query },
      body: parseBody(await readBody(req), req.headers['content-type']),
      cookies: {},
    });
    const response = Object.assign(res, {
      status(code: number) {
        res.statusCode = code;
        return response;
      },
      json(body: unknown) {
        res.setHeader('Content-Type', 'application/json; charset=utf-8');
        res.end(JSON.stringify(body));
        return response;
      },
      send(body: unknown) {
        res.end(typeof body === 'string' || Buffer.isBuffer(body) ? body : JSON.stringify(body));
        return response;
      },
    });
    const module = await server.ssrLoadModule(path.join(repo, 'api', `${target.name}.ts`));
    await module.default(request, response);
  } catch (error) {
    server.config.logger.error(`api/${target.name}.ts threw: ${String(error)}`);
    if (!res.headersSent) res.writeHead(500);
    res.end('FUNCTION_INVOCATION_FAILED');
  }
}

/** Passes a request on and its answer back, redirects included. */
export async function forward(
  to: string,
  req: IncomingMessage,
  res: ServerResponse,
  headers: Record<string, string> = {}
): Promise<void> {
  try {
    const body = await readBody(req);
    const passedOn = new Headers(headers);
    // The backend tells readers from mail scanners by the last two.
    passedOn.set('X-Forwarded-For', req.socket.remoteAddress ?? '');
    for (const name of ['content-type', 'user-agent']) {
      const value = req.headers[name];
      if (typeof value === 'string') passedOn.set(name, value);
    }
    const answer = await fetch(to, {
      method: req.method,
      headers: passedOn,
      body: body.length ? new Uint8Array(body) : undefined,
      redirect: 'manual',
    });
    res.statusCode = answer.status;
    for (const name of ['content-type', 'location']) {
      const value = answer.headers.get(name);
      if (value) res.setHeader(name, value);
    }
    res.end(Buffer.from(await answer.arrayBuffer()));
  } catch (error) {
    res
      .writeHead(502, { 'Content-Type': 'text/plain' })
      .end(`The backend did not answer: ${String(error)}\n`);
  }
}

async function readBody(req: IncomingMessage): Promise<Buffer> {
  const chunks: Buffer[] = [];
  for await (const chunk of req) chunks.push(chunk as Buffer);
  return Buffer.concat(chunks);
}

function parseBody(raw: Buffer, type: string | undefined): unknown {
  if (!raw.length) return undefined;
  const text = raw.toString();
  return type?.includes('application/json') ? (JSON.parse(text) as unknown) : text;
}
