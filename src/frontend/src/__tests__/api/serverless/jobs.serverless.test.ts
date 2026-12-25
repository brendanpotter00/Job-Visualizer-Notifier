import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import type { Mock } from 'vitest';
import type { VercelRequest, VercelResponse } from '@vercel/node';
import handler from '../../../../../../api/jobs';

/**
 * Build a stand-in for the upstream `fetch` Response.
 *
 * `headers.get` is case-insensitive on purpose: the handler looks the cursor up
 * as lowercase `x-next-cursor` while the backend emits `X-Next-Cursor`, and a
 * case-sensitive mock would let a real casing bug pass here.
 */
function mockJsonResponse(status: number, body: unknown, headers: Record<string, string> = {}) {
  const serialized = JSON.stringify(body);
  const lookup = new Map(Object.entries(headers).map(([key, value]) => [key.toLowerCase(), value]));
  if (!lookup.has('content-type')) lookup.set('content-type', 'application/json');
  return {
    status,
    headers: { get: (key: string) => lookup.get(key.toLowerCase()) ?? null },
    text: async () => serialized,
    json: async () => body,
  };
}

/**
 * The multi-select filters on `GET /api/jobs/search`.
 *
 * Restated here rather than imported from `api/jobs.ts` so the test asserts the
 * wire contract independently — importing the constant would make a deletion
 * from it invisible.
 */
const REPEATABLE_PARAMS = [
  'category',
  'subcategory',
  'level',
  'company',
  'company_category',
  'location',
  'include',
  'exclude',
] as const;

/** A realistic search response body: page 1 carries `meta`, later pages don't. */
const SEARCH_PAGE = {
  jobs: [{ id: 'job-1', title: 'Backend Engineer' }],
  nextCursor: 'eyJmc2EiOiIyMDI2LTA4LTEwIn0',
  meta: { filteredTotal: 42, countLast24h: 7, countLast3h: 2 },
};

describe('/api/jobs serverless function', () => {
  let mockReq: Partial<VercelRequest>;
  let mockRes: Partial<VercelResponse>;
  let fetchMock: ReturnType<typeof vi.fn>;

  /** The URL the proxy actually requested upstream, parsed. */
  function forwardedUrl(): URL {
    expect(fetchMock).toHaveBeenCalledTimes(1);
    return new URL(fetchMock.mock.calls[0][0] as string);
  }

  function forwardedParams(): URLSearchParams {
    return forwardedUrl().searchParams;
  }

  function forwardedHeaders(): Record<string, string> {
    const options = fetchMock.mock.calls[0][1] as RequestInit;
    return (options.headers ?? {}) as Record<string, string>;
  }

  const originalFetch = global.fetch;

  beforeEach(() => {
    mockReq = { method: 'GET', query: {}, headers: {}, body: undefined };

    mockRes = {
      status: vi.fn().mockReturnThis(),
      json: vi.fn().mockReturnThis(),
      end: vi.fn().mockReturnThis(),
      setHeader: vi.fn().mockReturnThis(),
    };

    fetchMock = vi.fn();
    // Restored in `afterEach` — a replaced global outlives the file otherwise
    // and leaks into whatever the runner schedules next in this worker.
    global.fetch = fetchMock as unknown as typeof fetch;

    delete process.env.BACKEND_API_URL;
    delete process.env.INTERNAL_API_KEY;
  });

  afterEach(() => {
    global.fetch = originalFetch;
    vi.clearAllMocks();
    delete process.env.BACKEND_API_URL;
    delete process.env.INTERNAL_API_KEY;
  });

  describe('sub-path routing', () => {
    it('forwards ?path=search to the backend search endpoint', async () => {
      // vercel.json rewrites /api/jobs/search -> /api/jobs?path=search, so the
      // sub-path arrives as a query param and has to be re-attached to the URL.
      mockReq.query = { path: 'search', since: '2026-08-09T00:00:00.000Z', limit: '100' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, SEARCH_PAGE));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      const url = forwardedUrl();
      expect(url.origin).toBe('http://localhost:8000');
      expect(url.pathname).toBe('/api/jobs/search');
    });

    it('forwards ?path=facets, the other allowlisted sub-path', async () => {
      mockReq.query = { path: 'facets' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, { job_categories: [], job_levels: [] }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      // No params at all means no trailing '?' — the backend route is exact.
      expect(fetchMock.mock.calls[0][0]).toBe('http://localhost:8000/api/jobs/facets');
      expect(mockRes.status).toHaveBeenCalledWith(200);
    });

    it('forwards ?path=settings, the public flag read', async () => {
      mockReq.query = { path: 'settings' };
      fetchMock.mockResolvedValue(
        mockJsonResponse(200, { sweSubcategoriesEnabled: false })
      );

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock.mock.calls[0][0]).toBe(
        'http://localhost:8000/api/jobs/settings'
      );
      expect(mockRes.status).toHaveBeenCalledWith(200);
    });

    /**
     * The allowlist is a security boundary, not a typo guard: this proxy attaches
     * the internal key unconditionally, so anything it forwards clears the
     * backend's require_internal_key middleware.
     *
     * Widening to `:source/:job` (the by-id detail read) means any EXACTLY-two
     * segment path under `/api/jobs` now forwards — but that only ever reaches
     * the read-only `GET /api/jobs/{source_id}/{job_id}` lookup, which 404s on a
     * miss. It cannot reach the mutating enrichment routes: those live under a
     * DIFFERENT prefix (`/api/internal/enrichment`), so the only way there is a
     * traversal (`../internal/...`), still rejected in canonicalization. The
     * cases below stay refused at the proxy: one segment that is not an
     * allowlisted literal, a path too deep for the detail route, a wrong-case
     * spelling, and traversals in both the string and array forms.
     */
    it.each<[string, string | string[]]>([
      ['an internal enrichment route', 'enrich'],
      ['a path too deep for the detail route', 'enrichment/next/deep'],
      ['the internal prefix itself', 'internal'],
      ['the internal pending route', 'internal/enrichment/pending'],
      ['a traversal out of the prefix', '../jobs-qa/scraper-health'],
      ['a different case spelling', 'Search'],
      ['a traversal smuggled through the array form', ['..', 'internal']],
    ])('404s %s and never calls upstream', async (_label, pathValue) => {
      mockReq.query = { path: pathValue };

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(404);
      // The SHARED rejection body (`PROXY_REJECTION` in api/_utils/proxyPath.ts),
      // not this proxy's old hand-rolled `{ error: 'Not found' }`. Adopting
      // `resolveProxyPath` here put /api/jobs behind the same control as the
      // other seven proxies — which is the point, and it means the shape is
      // theirs: `proxyAllowlistGuard.ts` and jobs-qa already assert this one.
      expect(mockRes.json).toHaveBeenCalledWith({ detail: 'Not Found' });
      // Forwarding and letting the backend decide is exactly the hole the
      // allowlist closes — the proxy holds the shared secret.
      expect(fetchMock).not.toHaveBeenCalled();
    });

    it('forwards the legacy list path when no sub-path is given', async () => {
      mockReq.query = {};
      fetchMock.mockResolvedValue(mockJsonResponse(200, []));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock.mock.calls[0][0]).toBe('http://localhost:8000/api/jobs');
    });

    it('forwards the two-segment detail route to GET /api/jobs/{source}/{id}', async () => {
      // The WebMCP `get_job` tool reads one posting by (source, id). vercel.json's
      // single `:path(.*)` capture hands the sub-path in as one slash-bearing
      // string, which canonicalizes to two segments and matches `:source/:job`.
      mockReq.query = { path: 'microsoft/abc-123' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, { id: 'abc-123', title: 'SWE' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      const url = forwardedUrl();
      expect(url.pathname).toBe('/api/jobs/microsoft/abc-123');
      // A detail read carries no query filters — the URL is the bare path.
      expect(url.search).toBe('');
      expect(mockRes.status).toHaveBeenCalledWith(200);
    });

    it('forwards a detail route whose job id is literally `internal`', async () => {
      // `internal` is only refused as the ROUTER segment right after `/api` —
      // the one position that selects the JWT-less `/api/internal/*` router.
      // Here it is data under `/api/jobs`, and 404ing it would hide a real row.
      mockReq.query = { path: 'greenhouse:acme/internal' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, { id: 'internal' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock.mock.calls[0][0]).toBe(
        'http://localhost:8000/api/jobs/greenhouse:acme/internal'
      );
    });

    it('404s a detail route whose source id would traverse the prefix', async () => {
      // The by-id widen must not reopen the traversal hole: `..` as a segment is
      // rejected in canonicalization before the `:source/:job` pattern is tried.
      mockReq.query = { path: '../internal/enrichment' };

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(404);
      expect(fetchMock).not.toHaveBeenCalled();
    });
  });

  describe('backend authentication', () => {
    it('attaches the internal key so the backend middleware admits the request', async () => {
      // Without this header every search returns 401 from require_internal_key
      // and the Recent page renders an error instead of jobs.
      process.env.INTERNAL_API_KEY = 'shared-secret-abc';
      mockReq.query = { path: 'search', since: '2026-08-09T00:00:00.000Z' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, SEARCH_PAGE));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(forwardedHeaders()).toEqual({ 'X-Internal-Key': 'shared-secret-abc' });
    });

    it('omits the internal key when none is configured, so local dev still works', async () => {
      mockReq.query = { path: 'search' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, SEARCH_PAGE));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(forwardedHeaders()).toEqual({});
    });

    it("forwards the caller's bearer token so the backend can scope private boards", async () => {
      // The search endpoint resolves the reader from this header and uses it to
      // include their OWN custom companies (`visibility='user'`) in the feed.
      // Dropping it here made the backend see every reader as anonymous, so it
      // correctly hid those boards — from the person who added them. Silent: the
      // request still 200s and only the rows you added yourself go missing.
      process.env.INTERNAL_API_KEY = 'shared-secret-abc';
      mockReq.headers = { authorization: 'Bearer token-xyz' };
      mockReq.query = { path: 'search', since: '2026-08-09T00:00:00.000Z' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, SEARCH_PAGE));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(forwardedHeaders()).toEqual({
        'X-Internal-Key': 'shared-secret-abc',
        Authorization: 'Bearer token-xyz',
      });
    });

    it('sends no Authorization when the caller sent none, keeping anonymous anonymous', async () => {
      // The backend's private-company guard keys off the ABSENCE of a viewer, so
      // an invented header here would be the one way to hand it a viewer the
      // request never had.
      mockReq.headers = {};
      mockReq.query = { path: 'search' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, SEARCH_PAGE));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(forwardedHeaders()).not.toHaveProperty('Authorization');
    });

    it('marks the search response uncacheable, because it now varies by viewer', async () => {
      // The body includes the caller's own `visibility='user'` boards, resolved
      // by the backend from the Authorization header this proxy forwards. Two
      // readers sending the same query string get different rows, so a shared
      // cache keyed on the URL would serve one of them the other's private
      // board.
      //
      // Asserted HERE and not only on the backend because `forwardResponse`
      // copies status + body only — the backend's own Cache-Control and Vary die
      // at this hop, exactly like `X-Next-Cursor` does.
      mockReq.query = { path: 'search' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, SEARCH_PAGE));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.setHeader).toHaveBeenCalledWith('Cache-Control', 'private, no-store');
      expect(mockRes.setHeader).toHaveBeenCalledWith('Vary', 'Authorization');
      // ...and it must never pick up the facets sub-path's day-long edge cache.
      expect(mockRes.setHeader).not.toHaveBeenCalledWith(
        'Vercel-CDN-Cache-Control',
        expect.anything(),
      );
    });
  });

  describe('search: multi-value filters stay repeated params', () => {
    it.each(REPEATABLE_PARAMS)('forwards a single %s value unchanged', async (name) => {
      // Vercel gives a string (not a one-element array) for a param sent once;
      // both shapes have to land on the same wire format.
      mockReq.query = { path: 'search', [name]: 'alpha' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, SEARCH_PAGE));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(forwardedParams().getAll(name)).toEqual(['alpha']);
    });

    it('carries every filter of a fully-loaded search in one request', async () => {
      // The shape the Recent page actually sends once a user has picked from
      // every dropdown — no filter may be dropped or flattened on the way through.
      mockReq.query = {
        path: 'search',
        since: '2026-08-09T12:00:00.000Z',
        limit: '100',
        cursor: 'eyJwYWdlIjoyfQ',
        company: ['google', 'stripe'],
        category: ['software_engineering'],
        subcategory: ['backend', 'frontend'],
        level: ['entry', 'senior'],
        company_category: ['big_tech', 'fintech'],
        location: ['Austin, TX, US'],
        include: ['rust', 'distributed systems'],
        exclude: ['clearance required'],
      };
      fetchMock.mockResolvedValue(mockJsonResponse(200, SEARCH_PAGE));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      const params = forwardedParams();
      expect(params.get('since')).toBe('2026-08-09T12:00:00.000Z');
      expect(params.get('limit')).toBe('100');
      expect(params.get('cursor')).toBe('eyJwYWdlIjoyfQ');
      expect(params.getAll('company')).toEqual(['google', 'stripe']);
      expect(params.getAll('category')).toEqual(['software_engineering']);
      // TWO appended params, never the comma-joined 'backend,frontend' that
      // `String(array)` would produce — that would reach the backend as one
      // bogus slug and match nothing, with a 200.
      expect(params.getAll('subcategory')).toEqual(['backend', 'frontend']);
      expect(params.getAll('level')).toEqual(['entry', 'senior']);
      // Both values, appended. Dropped here, a Company type pick would come
      // back as an unfiltered 200.
      expect(params.getAll('company_category')).toEqual(['big_tech', 'fintech']);
      expect(params.getAll('location')).toEqual(['Austin, TX, US']);
      expect(params.getAll('include')).toEqual(['rust', 'distributed systems']);
      expect(params.getAll('exclude')).toEqual(['clearance required']);
    });

    it('drops query params outside the allowlist', async () => {
      // Documented behavior: an unforwarded param is silently dropped rather than
      // rejected, so nothing a caller invents can reach the backend.
      mockReq.query = { path: 'search', q: 'sql injection', internal_only: '1' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, SEARCH_PAGE));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      const params = forwardedParams();
      expect(params.has('q')).toBe(false);
      expect(params.has('internal_only')).toBe(false);
    });
  });

  describe('search: filters are forwarded on PRESENCE, not truthiness', () => {
    it('forwards an empty value sitting alongside a real one', async () => {
      // ?include=rust&include= — the array form of the same caller bug.
      mockReq.query = { path: 'search', include: ['rust', ''] };
      fetchMock.mockResolvedValue(mockJsonResponse(422, { detail: 'Invalid include value' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(forwardedParams().getAll('include')).toEqual(['rust', '']);
    });

    it('lets the backend 422 for an empty filter reach the caller', async () => {
      // End-to-end statement of why presence-forwarding matters: the caller sees
      // the error, not a page of jobs.
      mockReq.query = { path: 'search', include: '' };
      fetchMock.mockResolvedValue(mockJsonResponse(422, { detail: 'Invalid include value' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(forwardedUrl().search).toContain('include=');
      expect(mockRes.status).toHaveBeenCalledWith(422);
      expect(mockRes.json).toHaveBeenCalledWith({ detail: 'Invalid include value' });
    });

    it.each(['since', 'cursor'])('forwards an empty %s so paging fails loudly', async (name) => {
      // A dropped empty cursor would restart the walk at page 1 with a 200 —
      // an infinite loop that looks like success.
      mockReq.query = { path: 'search', [name]: '' };
      fetchMock.mockResolvedValue(mockJsonResponse(422, { detail: 'bad' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(forwardedParams().has(name)).toBe(true);
    });

    it('omits a filter the caller never sent', async () => {
      // Presence-forwarding must not turn "absent" into "empty" — an absent
      // filter is the legitimate "no filter" case and would 422 if sent empty.
      mockReq.query = { path: 'search', since: '2026-08-09T00:00:00.000Z' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, SEARCH_PAGE));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      const params = forwardedParams();
      for (const name of REPEATABLE_PARAMS) expect(params.has(name)).toBe(false);
      expect(params.has('cursor')).toBe(false);
    });
  });

  describe('legacy list path', () => {
    it('forwards the single-valued company/category/level filters', async () => {
      mockReq.query = {
        company: 'google',
        category: 'backend',
        level: 'senior',
        status: 'OPEN',
        limit: '5000',
        offset: '0',
        since: '2026-08-01T00:00:00.000Z',
      };
      fetchMock.mockResolvedValue(mockJsonResponse(200, []));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      const url = forwardedUrl();
      expect(url.pathname).toBe('/api/jobs');
      expect(url.searchParams.get('company')).toBe('google');
      expect(url.searchParams.get('category')).toBe('backend');
      expect(url.searchParams.get('level')).toBe('senior');
      expect(url.searchParams.get('status')).toBe('OPEN');
      expect(url.searchParams.get('limit')).toBe('5000');
      expect(url.searchParams.get('offset')).toBe('0');
      expect(url.searchParams.get('since')).toBe('2026-08-01T00:00:00.000Z');
    });

    it('forwards the multi-company `companies` param', async () => {
      // Distinct from search's repeated `company`: the legacy endpoint takes one
      // comma-joined scalar, and company IDs are slugs so joining is safe there.
      mockReq.query = { companies: 'google,stripe,netflix' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, []));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(forwardedParams().get('companies')).toBe('google,stripe,netflix');
    });

    it('drops an empty category/level here, unlike on search', async () => {
      // Deliberate divergence, not an oversight: this endpoint has no repeated-
      // param contract to violate, so an empty facet filter genuinely means
      // "no filter" and forwarding it would 422 a legitimate request.
      mockReq.query = { category: '', level: '', company: '' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, []));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock.mock.calls[0][0]).toBe('http://localhost:8000/api/jobs');
    });

    it('re-emits X-Next-Cursor so the keyset walk can continue', async () => {
      // forwardResponse copies status + body ONLY. Losing this header is silent
      // in exactly the wrong way: the array forwards fine, the SPA sees no token,
      // and the walk stops after page 1 looking like a legitimate end of results.
      mockReq.query = { since: '2026-08-01T00:00:00.000Z', limit: '500' };
      fetchMock.mockResolvedValue(
        mockJsonResponse(200, [], { 'X-Next-Cursor': 'eyJmc2EiOiIyMDI2LTA4LTAxIn0' })
      );

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.setHeader).toHaveBeenCalledWith(
        'X-Next-Cursor',
        'eyJmc2EiOiIyMDI2LTA4LTAxIn0'
      );
    });

    it('sets the cursor header before the body is flushed', async () => {
      // forwardResponse ENDS the response; a setHeader after it would throw
      // ERR_HTTP_HEADERS_SENT in production while passing a naive equality test.
      mockReq.query = { since: '2026-08-01T00:00:00.000Z' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, [], { 'X-Next-Cursor': 'tok' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      const headerOrder = (mockRes.setHeader as unknown as Mock).mock.invocationCallOrder[0];
      const statusOrder = (mockRes.status as unknown as Mock).mock.invocationCallOrder[0];
      expect(headerOrder).toBeLessThan(statusOrder);
    });

    it('omits X-Next-Cursor on the last page, the end-of-results signal', async () => {
      mockReq.query = { since: '2026-08-01T00:00:00.000Z' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, []));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.setHeader).not.toHaveBeenCalled();
    });

    it('forwards the opaque cursor verbatim on the next page request', async () => {
      const cursor = 'eyJmaXJzdF9zZWVuX2F0IjoiMjAyNi0wOC0wMVQwMDowMDowMFoifQ==';
      mockReq.query = { since: '2026-08-01T00:00:00.000Z', cursor };
      fetchMock.mockResolvedValue(mockJsonResponse(200, []));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(forwardedParams().get('cursor')).toBe(cursor);
    });
  });

  describe('response pass-through', () => {
    it.each([400, 401, 422, 500, 503])('passes backend status %i through', async (status) => {
      mockReq.query = { path: 'search' };
      fetchMock.mockResolvedValue(mockJsonResponse(status, { detail: 'upstream said so' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(status);
      expect(mockRes.json).toHaveBeenCalledWith({ detail: 'upstream said so' });
    });

    it('returns 500 when the upstream fetch throws', async () => {
      mockReq.query = { path: 'search' };
      fetchMock.mockRejectedValue(new Error('ECONNREFUSED'));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(500);
      expect(mockRes.json).toHaveBeenCalledWith({ error: 'Failed to fetch from backend' });
    });
  });
});
