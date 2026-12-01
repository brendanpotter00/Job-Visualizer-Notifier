import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import type { VercelRequest, VercelResponse } from '@vercel/node';
import handler from '../../../../../../api/admin';
import { expectNoKeyedUpstreamCall, runProxyAllowlistGuard } from './proxyAllowlistGuard';
import { WILDCARD_TAIL_ESCAPES } from './proxyAttackVectors';

function mockJsonResponse(status: number, body: unknown) {
  const serialized = JSON.stringify(body);
  return {
    status,
    headers: {
      get: (key: string) => (key === 'content-type' ? 'application/json' : null),
    },
    text: async () => serialized,
    json: async () => body,
  };
}

describe('/api/admin serverless function', () => {
  let mockReq: Partial<VercelRequest>;
  let mockRes: Partial<VercelResponse>;
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    mockReq = {
      method: 'GET',
      query: {},
      headers: {},
      body: undefined,
    };

    mockRes = {
      status: vi.fn().mockReturnThis(),
      json: vi.fn().mockReturnThis(),
      end: vi.fn().mockReturnThis(),
    };

    fetchMock = vi.fn();
    global.fetch = fetchMock as unknown as typeof fetch;

    delete process.env.BACKEND_API_URL;
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it('proxies GET /api/admin/users to the backend', async () => {
    mockReq.query = { path: 'users' };
    fetchMock.mockResolvedValue(mockJsonResponse(200, { users: [] }));

    await handler(mockReq as VercelRequest, mockRes as VercelResponse);

    expect(fetchMock).toHaveBeenCalledWith(
      'http://localhost:8000/api/admin/users',
      expect.any(Object)
    );
  });

  it('proxies GET /api/admin/users/stats to the backend', async () => {
    mockReq.query = { path: ['users', 'stats'] };
    fetchMock.mockResolvedValue(mockJsonResponse(200, { totalUsers: 0 }));

    await handler(mockReq as VercelRequest, mockRes as VercelResponse);

    expect(fetchMock).toHaveBeenCalledWith(
      'http://localhost:8000/api/admin/users/stats',
      expect.any(Object)
    );
  });

  it('forwards every list query param (paging, selection, switch, sort)', async () => {
    // The admin tables keep their whole view in the query string: the page,
    // the size, the selection and the sort. A proxy that dropped one would
    // answer 200 with the wrong rows (page 1, every category, least sure
    // first) and no error anywhere.
    const view = {
      limit: '25',
      offset: '50',
      category: 'business_ops',
      subcategory: 'accounting',
      noSubcategory: 'false',
      lowOnly: 'true',
      sort: 'subcategory',
      dir: 'desc',
    };
    mockReq.query = { path: ['enrichment', 'jobs'], ...view };
    fetchMock.mockResolvedValue(mockJsonResponse(200, { rows: [], total: 0 }));

    await handler(mockReq as VercelRequest, mockRes as VercelResponse);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const target = new URL(fetchMock.mock.calls[0][0] as string);
    expect(target.pathname).toBe('/api/admin/enrichment/jobs');
    expect(Object.fromEntries(target.searchParams)).toEqual(view);
  });

  it('forwards GET /api/admin/email-digest/stats with its days param', async () => {
    mockReq.query = { path: ['email-digest', 'stats'], days: '30' };
    mockReq.headers = { authorization: 'Bearer admin-token' };
    fetchMock.mockResolvedValue(
      mockJsonResponse(200, {
        days: 30,
        daily: [],
        topUsers: [],
        totals: { sends: 0, clicks: 0, uniqueClickers: 0, clicksAll: 0 },
      })
    );

    await handler(mockReq as VercelRequest, mockRes as VercelResponse);

    expect(fetchMock).toHaveBeenCalledWith(
      'http://localhost:8000/api/admin/email-digest/stats?days=30',
      expect.any(Object)
    );
    const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
    expect(calledOptions.method).toBe('GET');
    expect((calledOptions.headers as Record<string, string>).Authorization).toBe(
      'Bearer admin-token'
    );
  });

  it('forwards GET /api/admin/email-digest/preview with its user_id param', async () => {
    mockReq.query = { path: 'email-digest/preview', user_id: 'u-1' };
    fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

    await handler(mockReq as VercelRequest, mockRes as VercelResponse);

    expect(fetchMock).toHaveBeenCalledWith(
      'http://localhost:8000/api/admin/email-digest/preview?user_id=u-1',
      expect.any(Object)
    );
  });

  it.each(['send-test', 'run-now'])(
    'forwards POST /api/admin/email-digest/%s',
    async (action) => {
      mockReq.method = 'POST';
      mockReq.query = { path: ['email-digest', action] };
      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        `http://localhost:8000/api/admin/email-digest/${action}`,
        expect.any(Object)
      );
      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      expect(calledOptions.method).toBe('POST');
    }
  );

  it.each([
    'enrichment/health',
    'enrichment/needs-human',
    'enrichment/ticks',
    'enrichment/recent',
    'enrichment/jobs/greenhouse_api/q-1/confirm',
    // Replaced by `enrichment/jobs` (every labelled job, `lowOnly` narrows).
    'enrichment/low-confidence',
  ])('refuses the retired enrichment route %s without calling the backend', async (path) => {
    mockReq.query = { path };

    await handler(mockReq as VercelRequest, mockRes as VercelResponse);

    expect(fetchMock).not.toHaveBeenCalled();
    expect(mockRes.status).toHaveBeenCalledWith(404);
  });

  it('forwards the Authorization header to the backend', async () => {
    // The whole /api/admin/* surface is admin-gated by require_admin. Losing
    // the Bearer token at the proxy returns 401 for every authenticated
    // call, so this assertion is load-bearing.
    mockReq.query = { path: 'users' };
    mockReq.headers = { authorization: 'Bearer eyJhbGciOiJSUzI1NiJ9.test-token' };
    fetchMock.mockResolvedValue(mockJsonResponse(200, { users: [] }));

    await handler(mockReq as VercelRequest, mockRes as VercelResponse);

    expect(fetchMock).toHaveBeenCalledWith(
      'http://localhost:8000/api/admin/users',
      expect.objectContaining({
        method: 'GET',
        headers: expect.objectContaining({
          Authorization: 'Bearer eyJhbGciOiJSUzI1NiJ9.test-token',
        }),
      })
    );
  });

  it('omits Authorization when no header is provided (anonymous → backend returns 401)', async () => {
    mockReq.query = { path: 'users' };
    mockReq.headers = {};
    fetchMock.mockResolvedValue(mockJsonResponse(401, { detail: 'Authentication required' }));

    await handler(mockReq as VercelRequest, mockRes as VercelResponse);

    const callArgs = fetchMock.mock.calls[0][1];
    expect(callArgs.headers).not.toHaveProperty('Authorization');
  });

  it('returns 502 when the upstream fetch throws', async () => {
    mockReq.query = { path: 'users' };
    fetchMock.mockRejectedValue(new Error('ECONNREFUSED'));

    await handler(mockReq as VercelRequest, mockRes as VercelResponse);

    expect(mockRes.status).toHaveBeenCalledWith(502);
    expect(mockRes.json).toHaveBeenCalledWith(
      expect.objectContaining({
        error: 'Upstream backend unavailable',
      })
    );
  });

  it('forwards the response status code and body from the backend', async () => {
    mockReq.query = { path: 'users' };
    fetchMock.mockResolvedValue(mockJsonResponse(403, { detail: 'Admin access required' }));

    await handler(mockReq as VercelRequest, mockRes as VercelResponse);

    expect(mockRes.status).toHaveBeenCalledWith(403);
    expect(mockRes.json).toHaveBeenCalledWith({ detail: 'Admin access required' });
  });

  it('forwards POST /api/admin/users/{id}/admin (grant) and passes 204 through with no body', async () => {
    // Grant returns 204 with no body — forwardResponse must short-circuit
    // and not attach a JSON envelope. Without that, RFC 9110 §15.3.5 is
    // violated and strict HTTP clients (or anything that asserts
    // body-length === 0 on 204) trip.
    mockReq.method = 'POST';
    mockReq.query = { path: ['users', 'target-1', 'admin'] };
    fetchMock.mockResolvedValue({
      status: 204,
      headers: {
        get: () => null, // no content-type on a 204 — typical
      },
      text: async () => '',
      json: async () => ({}),
    });

    await handler(mockReq as VercelRequest, mockRes as VercelResponse);

    expect(fetchMock).toHaveBeenCalledWith(
      'http://localhost:8000/api/admin/users/target-1/admin',
      expect.objectContaining({ method: 'POST' })
    );
    expect(mockRes.status).toHaveBeenCalledWith(204);
    expect(mockRes.end).toHaveBeenCalled();
    // ``json`` must NOT have been called for a 204 — that would attach a body.
    expect(mockRes.json).not.toHaveBeenCalled();
  });

  it('forwards DELETE /api/admin/users/{id}/admin (revoke) and passes 204 through with no body', async () => {
    mockReq.method = 'DELETE';
    mockReq.query = { path: ['users', 'target-2', 'admin'] };
    fetchMock.mockResolvedValue({
      status: 204,
      headers: { get: () => null },
      text: async () => '',
      json: async () => ({}),
    });

    await handler(mockReq as VercelRequest, mockRes as VercelResponse);

    expect(fetchMock).toHaveBeenCalledWith(
      'http://localhost:8000/api/admin/users/target-2/admin',
      expect.objectContaining({ method: 'DELETE' })
    );
    expect(mockRes.status).toHaveBeenCalledWith(204);
    expect(mockRes.end).toHaveBeenCalled();
    expect(mockRes.json).not.toHaveBeenCalled();
  });

  it('forwards request body for non-PUT/POST methods (PATCH with body)', async () => {
    // Today's admin endpoints have no body. The next admin endpoint with a
    // PATCH (or DELETE) body would silently drop it under the previous
    // PUT/POST-only restriction. This test pins the contract: any method
    // with ``req.body != null`` must forward the body upstream.
    mockReq.method = 'PATCH';
    mockReq.query = { path: ['users', 'target-3', 'admin'] };
    mockReq.body = { role: 'super-admin' };
    fetchMock.mockResolvedValue(mockJsonResponse(200, { ok: true }));

    await handler(mockReq as VercelRequest, mockRes as VercelResponse);

    const [, fetchOptions] = fetchMock.mock.calls[0];
    expect(fetchOptions.method).toBe('PATCH');
    // Body should be JSON-stringified (req.body is a plain object).
    expect(fetchOptions.body).toBe(JSON.stringify({ role: 'super-admin' }));
  });
});

/**
 * The allowlist that closed the production `?path=` traversal.
 *
 * `legitimate` below is the full `/api/admin` route table from
 * `app.openapi()["paths"]`, cross-checked against `features/admin/adminApi.ts`
 * (the only caller). Every one is `Depends(require_admin)` on the backend, so
 * the allowlist is defence in depth here — but it is what stops `/api/admin`
 * being a doorway into `/api/internal/*`, which has no JWT gate at all.
 *
 * `locations/aliases/*` is the one wildcard, matching the backend's
 * `{raw_text:path}` converter: real alias keys ("EMEA / Remote") carry literal
 * slashes, so the key genuinely spans segments. The prefix is still fixed and
 * dot segments are already rejected, so it cannot escape the alias subtree —
 * the traversal vectors above are run against this proxy like every other.
 */
runProxyAllowlistGuard({
  name: 'admin',
  prefix: '/api/admin',
  handler,
  legitimate: [
    ['users', '/api/admin/users'],
    ['users/stats', '/api/admin/users/stats'],
    ['users/u-1/visits', '/api/admin/users/u-1/visits'],
    [['users', 'u-1', 'admin'], '/api/admin/users/u-1/admin'],
    ['feedback', '/api/admin/feedback'],
    ['jobs/job-1/normalize', '/api/admin/jobs/job-1/normalize'],
    ['locations/aliases', '/api/admin/locations/aliases'],
    ['locations/aliases/sunnyvale', '/api/admin/locations/aliases/sunnyvale'],
    // {raw_text:path}: a real alias key spanning two segments.
    // The space is percent-encoded by `fetch`'s URL parser; the slash stays a
    // separator, which is exactly what the backend's {raw_text:path} expects.
    ['locations/aliases/emea / remote', '/api/admin/locations/aliases/emea%20/%20remote'],
    ['locations/alias-originals', '/api/admin/locations/alias-originals'],
    ['locations/health', '/api/admin/locations/health'],
    ['locations/integrity', '/api/admin/locations/integrity'],
    ['locations/problem-jobs', '/api/admin/locations/problem-jobs'],
    ['locations/re-normalize-all', '/api/admin/locations/re-normalize-all'],
    ['locations/reverse', '/api/admin/locations/reverse'],
    ['enrichment/summary', '/api/admin/enrichment/summary'],
    ['enrichment/jobs', '/api/admin/enrichment/jobs'],
    [
      'enrichment/jobs/greenhouse:openai/q-1/correct',
      '/api/admin/enrichment/jobs/greenhouse:openai/q-1/correct',
    ],
    [
      'enrichment/jobs/custom:u-x/q-1/reenrich',
      '/api/admin/enrichment/jobs/custom:u-x/q-1/reenrich',
    ],
    // Custom Companies (E7). Missing allowlist entries here produce a clean 404
    // in Vercel dev and production while everything still works against
    // localhost:8000 — a failure that looks like a routing bug and isn't.
    ['custom-companies', '/api/admin/custom-companies'],
    ['custom-companies/attempts', '/api/admin/custom-companies/attempts'],
    // Email digest (PLAN §3, §9): the Admin · Users "Email clicks" section and
    // the three digest helpers.
    ['email-digest/stats', '/api/admin/email-digest/stats'],
    ['email-digest/preview', '/api/admin/email-digest/preview'],
    ['email-digest/send-test', '/api/admin/email-digest/send-test'],
    ['email-digest/run-now', '/api/admin/email-digest/run-now'],
  ],
  normalizes: ['/users//stats/', '/api/admin/users/stats'],
  encodes: [
    ['users/u 1/visits', 'https://backend.test/api/admin/users/u%201/visits'],
    [
      'locations/aliases/emea / remote',
      'https://backend.test/api/admin/locations/aliases/emea%20/%20remote',
    ],
  ],
  methods: ['GET', 'POST', 'PUT', 'DELETE'],
});

/**
 * The wildcard subtree, attacked directly.
 *
 * `locations/aliases/*` is the only multi-segment entry in any of the seven
 * allowlists, and it is the only place where a traversal can be *inside* an
 * allowlisted route rather than instead of one. Mutation testing found this:
 * deleting the `..` rejection or the structural-hazard gate from the shared
 * canonicalizer left every other test green, because a mangled path missed the
 * narrow allowlists anyway — but the wildcard eats whatever follows it, so a
 * dot segment there resolves straight out of `/api/admin` and into
 * `/api/internal/enrichment/*` with the internal key attached.
 *
 * The canonicalizer is what stops it. These cases are what notice if it stops.
 */
describe('api/admin — the locations/aliases wildcard cannot be climbed', () => {
  let mockRes: Partial<VercelResponse>;
  let fetchMock: ReturnType<typeof vi.fn>;

  const WILDCARD_ESCAPES = [
    'locations/aliases/../../../internal/enrichment/pending',
    'locations/aliases/../../internal/enrichment/results',
    'locations/aliases/%2e%2e/%2e%2e/%2e%2e/internal/enrichment/pending',
    'locations/aliases/..%2F..%2F..%2Finternal%2Fenrichment%2Fpending',
    'locations/aliases/..\\..\\..\\internal\\enrichment\\pending',
    'locations/aliases/./../../../internal/enrichment/pending',
    'locations/aliases/x?limit=99999',
    'locations/aliases/x#/../../internal/enrichment/pending',
    'locations/aliases/%00/../../internal/enrichment/pending',
  ];

  beforeEach(() => {
    mockRes = {
      status: vi.fn().mockReturnThis(),
      json: vi.fn().mockReturnThis(),
      end: vi.fn().mockReturnThis(),
    };
    fetchMock = vi.fn().mockResolvedValue(mockJsonResponse(200, {}));
    global.fetch = fetchMock as unknown as typeof fetch;
    process.env.INTERNAL_API_KEY = 'test-internal-key';
    process.env.BACKEND_API_URL = 'https://backend.test';
  });

  afterEach(() => {
    delete process.env.INTERNAL_API_KEY;
    delete process.env.BACKEND_API_URL;
    vi.clearAllMocks();
  });

  it.each(WILDCARD_ESCAPES)('refuses %s', async (pathValue) => {
    const req = {
      method: 'PUT',
      query: { path: pathValue },
      headers: { authorization: 'Bearer admin-token' },
      body: { locations: [] },
    } as unknown as VercelRequest;

    await handler(req, mockRes as VercelResponse);

    expect(fetchMock).not.toHaveBeenCalled();
    expect(mockRes.status).toHaveBeenCalledWith(404);
  });

  describe.each(WILDCARD_TAIL_ESCAPES)('encoded climb: %s', (_label, tail) => {
    const pathValue = `locations/aliases/${tail}`;

    it.each([
      ['anonymous GET', 'GET', {}],
      ['admin GET', 'GET', { authorization: 'Bearer admin-token' }],
      ['admin PUT with a body', 'PUT', { authorization: 'Bearer admin-token' }],
    ] as const)(
      '%s is refused before the internal key is attached',
      async (_who, method, headers) => {
        const req = {
          method,
          query: { path: pathValue },
          headers,
          body: method === 'PUT' ? { locations: [] } : undefined,
        } as unknown as VercelRequest;

        await handler(req, mockRes as VercelResponse);

        expectNoKeyedUpstreamCall(fetchMock);
        expect(mockRes.status).toHaveBeenCalledWith(404);
        expect(mockRes.json).toHaveBeenCalledWith({ detail: 'Not Found' });
      }
    );
  });

  it('the production reproduction never reaches the /api/internal router', async () => {
    // The verifier's shape: the client sent `%25252e%25252e`, Vercel decoded it
    // once, and this is what `req.query.path` held. Before the fix it
    // canonicalized to `%2e%2e` (not `..`, so it passed), matched the wildcard,
    // and `fetch` collapsed it into a GET on /api/internal/* with
    // X-Internal-Key set.
    const req = {
      method: 'GET',
      query: {
        path: 'locations/aliases/%252e%252e/%252e%252e/%252e%252e/internal/enrichment/health',
      },
      headers: {},
      body: undefined,
    } as unknown as VercelRequest;

    await handler(req, mockRes as VercelResponse);

    expectNoKeyedUpstreamCall(fetchMock);
    expect(mockRes.status).toHaveBeenCalledWith(404);
  });

  it.each([
    // [label, req.query.path as Vercel delivers it, exact upstream URL]
    [
      'an alias key with a space and a comma',
      'locations/aliases/Austin, TX',
      'https://backend.test/api/admin/locations/aliases/Austin,%20TX',
    ],
    [
      'a unicode alias key',
      'locations/aliases/São Paulo',
      'https://backend.test/api/admin/locations/aliases/S%C3%A3o%20Paulo',
    ],
    [
      'a multi-segment unicode alias key',
      'locations/aliases/Zürich / Remote',
      'https://backend.test/api/admin/locations/aliases/Z%C3%BCrich%20/%20Remote',
    ],
    [
      'an array-form alias key',
      ['locations', 'aliases', 'München'],
      'https://backend.test/api/admin/locations/aliases/M%C3%BCnchen',
    ],
  ])('forwards %s with each segment percent-encoded by the proxy', async (_label, path, url) => {
    // The proxy encodes each validated segment itself rather than handing a raw
    // string to `fetch`'s URL parser, so the backend receives exactly the
    // segment that was validated. Compared as the EXACT string passed to
    // `fetch`, not the parsed pathname, so it proves the proxy did the encoding.
    const req = {
      method: 'PUT',
      query: { path },
      headers: { authorization: 'Bearer admin-token' },
      body: { locations: [] },
    } as unknown as VercelRequest;

    await handler(req, mockRes as VercelResponse);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe(url);
    const resolved = new URL(fetchMock.mock.calls[0][0] as string);
    expect(resolved.pathname.startsWith('/api/admin/locations/aliases/')).toBe(true);
    // Round-trips to the key the admin typed — what the backend's
    // `{raw_text:path}` converter will hand the handler after Uvicorn decodes.
    const tail = decodeURIComponent(
      resolved.pathname.slice('/api/admin/locations/aliases/'.length)
    );
    expect(tail).toBe(
      (Array.isArray(path) ? path.join('/') : path).replace('locations/aliases/', '')
    );
  });

  it('forwards an alias whose raw text is "Internal" — data, not the internal router', async () => {
    // Only the router segment right after `/api` is refused as `internal`. An
    // alias key is data inside `/api/admin/locations/aliases/`, and 404ing it
    // would make a real location string impossible to normalize.
    const req = {
      method: 'PUT',
      query: { path: 'locations/aliases/Internal' },
      headers: { authorization: 'Bearer admin-token' },
      body: { locations: [] },
    } as unknown as VercelRequest;

    await handler(req, mockRes as VercelResponse);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe(
      'https://backend.test/api/admin/locations/aliases/Internal'
    );
  });

  it.each([
    'locations/aliases/../../../internal/enrichment/health',
    'locations/aliases/../../Internal/enrichment/pending',
    'locations/aliases/\u2025/\u2025/\u2025/internal/enrichment/pending',
    'locations/aliases/..;/..;/..;/internal/enrichment/pending',
    'locations/aliases/\uFF0E\uFF0E\uFF0F\uFF0E\uFF0E\uFF0F\uFF0E\uFF0E\uFF0Finternal',
  ])('still refuses a climb to the internal router: %s', async (pathValue) => {
    const req = {
      method: 'GET',
      query: { path: pathValue },
      headers: {},
      body: undefined,
    } as unknown as VercelRequest;

    await handler(req, mockRes as VercelResponse);

    expectNoKeyedUpstreamCall(fetchMock);
    expect(mockRes.status).toHaveBeenCalledWith(404);
  });

  it('a legitimate multi-segment alias key still forwards, and stays inside the subtree', async () => {
    // The wildcard is not decoration: real alias keys carry literal slashes
    // ("EMEA / Remote"), which is why the backend declares {raw_text:path}.
    const req = {
      method: 'PUT',
      query: { path: 'locations/aliases/emea / remote' },
      headers: { authorization: 'Bearer admin-token' },
      body: { locations: [] },
    } as unknown as VercelRequest;

    await handler(req, mockRes as VercelResponse);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const resolved = new URL(fetchMock.mock.calls[0][0] as string);
    expect(resolved.pathname.startsWith('/api/admin/locations/aliases/')).toBe(true);
  });
});
