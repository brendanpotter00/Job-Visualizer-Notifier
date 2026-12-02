import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import type { VercelRequest, VercelResponse } from '@vercel/node';
import handler from '../../../../../../api/users';
import { runProxyAllowlistGuard } from './proxyAllowlistGuard';
import { getBackendUrl } from '../../../../../../api/_utils/backendUrl';

function mockJsonResponse(status: number, body: unknown) {
  const serialized = JSON.stringify(body);
  return {
    status,
    headers: { get: (key: string) => (key === 'content-type' ? 'application/json' : null) },
    // forwardResponse reads text first and JSON.parses, so provide both.
    text: async () => serialized,
    json: async () => body,
  };
}

function mockTextResponse(status: number, text: string, statusText = 'OK') {
  return {
    status,
    statusText,
    headers: { get: () => 'text/html' },
    text: async () => text,
  };
}

// Models a Response whose body-reading methods behave like a real empty body:
// `.json()` would throw on empty body (the bug before forwardResponse read
// text first), so we stub both and let forwardResponse pick the safe path.
function mockJsonResponseWithBody(status: number, body: string, statusText = 'No Content') {
  return {
    status,
    statusText,
    headers: { get: (key: string) => (key === 'content-type' ? 'application/json' : null) },
    text: async () => body,
    json: async () => {
      if (!body) throw new SyntaxError('Unexpected end of JSON input');
      return JSON.parse(body);
    },
  };
}

describe('/api/users serverless function', () => {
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
      // The real VercelResponse has this, and the handler calls it to re-emit
      // X-Next-Cursor (keyset pagination). Omitting it made every response whose
      // upstream carried that header throw inside the handler and land as a 500 —
      // the mock's shape, not the handler's behaviour, was the bug.
      setHeader: vi.fn().mockReturnThis(),
    };

    fetchMock = vi.fn();
    global.fetch = fetchMock as unknown as typeof fetch;

    delete process.env.BACKEND_API_URL;
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  describe('Path Parsing', () => {
    it('should proxy to /api/users with no path segments', async () => {
      mockReq.query = {};

      fetchMock.mockResolvedValue(mockJsonResponse(200, { id: '1', email: 'test@example.com' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith('http://localhost:8000/api/users', expect.any(Object));
    });

    // These four used to use `profile`, `settings/notifications`, `search` and
    // `me` — none of which are backend routes; they were placeholders chosen to
    // exercise the string plumbing. That is exactly the habit the allowlist
    // exists to break, so they now use real routes from PROXIED_ROUTES.
    it('should handle single path segment', async () => {
      mockReq.query = { path: 'visit' };

      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        'http://localhost:8000/api/users/visit',
        expect.any(Object)
      );
    });

    it('forwards POST /api/users/apply-click with its body', async () => {
      mockReq.method = 'POST';
      mockReq.query = { path: 'apply-click' };
      mockReq.body = { sourceId: 's', jobId: 'j', surface: 'recent' };

      fetchMock.mockResolvedValue(mockJsonResponse(204, null));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        'http://localhost:8000/api/users/apply-click',
        expect.any(Object)
      );
      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      expect(calledOptions.body).toBe('{"sourceId":"s","jobId":"j","surface":"recent"}');
    });

    it('forwards POST /api/users/onboarding with its body', async () => {
      mockReq.method = 'POST';
      mockReq.query = { path: 'onboarding' };
      mockReq.body = { category: ['growth'], skipped: false };

      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        'http://localhost:8000/api/users/onboarding',
        expect.any(Object)
      );
      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      expect(calledOptions.method).toBe('POST');
      expect(calledOptions.body).toBe('{"category":["growth"],"skipped":false}');
    });

    it('forwards GET /api/users/email-preferences with the bearer token', async () => {
      mockReq.query = { path: 'email-preferences' };
      mockReq.headers = { authorization: 'Bearer reader-token' };

      fetchMock.mockResolvedValue(
        mockJsonResponse(200, {
          dailyUpdatesEnabled: true,
          verified: true,
          eligibleReason: null,
        })
      );

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        'http://localhost:8000/api/users/email-preferences',
        expect.any(Object)
      );
      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      expect((calledOptions.headers as Record<string, string>).Authorization).toBe(
        'Bearer reader-token'
      );
      expect(mockRes.status).toHaveBeenCalledWith(200);
    });

    it('forwards PUT /api/users/email-preferences with its body', async () => {
      mockReq.method = 'PUT';
      mockReq.query = { path: 'email-preferences' };
      mockReq.body = { dailyUpdatesEnabled: false };

      fetchMock.mockResolvedValue(
        mockJsonResponse(200, {
          dailyUpdatesEnabled: false,
          verified: true,
          eligibleReason: 'daily_updates_off',
        })
      );

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        'http://localhost:8000/api/users/email-preferences',
        expect.any(Object)
      );
      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      expect(calledOptions.method).toBe('PUT');
      expect(calledOptions.body).toBe('{"dailyUpdatesEnabled":false}');
    });

    it('should handle multiple path segments as array', async () => {
      mockReq.query = { path: ['saved-filters', 'keyword-lists'] };

      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        'http://localhost:8000/api/users/saved-filters/keyword-lists',
        expect.any(Object)
      );
    });

    it('should forward query parameters', async () => {
      mockReq.query = { path: ['companies', 'jobs'], cursor: 'test', limit: '10' };

      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('http://localhost:8000/api/users/companies/jobs?'),
        expect.any(Object)
      );
      const calledUrl = fetchMock.mock.calls[0][0] as string;
      const url = new URL(calledUrl);
      expect(url.searchParams.get('cursor')).toBe('test');
      expect(url.searchParams.get('limit')).toBe('10');
    });

    it('should not append query string when no extra params exist', async () => {
      mockReq.query = { path: 'enabled-companies' };

      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        'http://localhost:8000/api/users/enabled-companies',
        expect.any(Object)
      );
    });
  });

  describe('Authorization Header Forwarding', () => {
    it('should forward Authorization header when present', async () => {
      mockReq.query = {};
      mockReq.headers = { authorization: 'Bearer eyJhbGciOiJSUzI1NiJ9.test' };

      fetchMock.mockResolvedValue(mockJsonResponse(200, { id: '1' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        expect.any(String),
        expect.objectContaining({
          headers: expect.objectContaining({
            Authorization: 'Bearer eyJhbGciOiJSUzI1NiJ9.test',
          }),
        })
      );
    });

    it('should not include Authorization header when absent', async () => {
      mockReq.query = {};
      mockReq.headers = {};

      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      const headers = calledOptions.headers as Record<string, string>;
      expect(headers).not.toHaveProperty('Authorization');
    });

    it('should always include Accept and Content-Type headers', async () => {
      mockReq.query = {};

      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        expect.any(String),
        expect.objectContaining({
          headers: expect.objectContaining({
            Accept: 'application/json',
            'Content-Type': 'application/json',
          }),
        })
      );
    });
  });

  describe('Request Body Forwarding', () => {
    it('should forward JSON body for PUT requests', async () => {
      mockReq.method = 'PUT';
      mockReq.query = {};
      mockReq.body = { displayName: 'New Name' };
      mockReq.headers = { authorization: 'Bearer token123' };

      fetchMock.mockResolvedValue(mockJsonResponse(200, { displayName: 'New Name' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      expect(calledOptions.method).toBe('PUT');
      expect(calledOptions.body).toBe('{"displayName":"New Name"}');
    });

    it('should forward string body for POST requests', async () => {
      mockReq.method = 'POST';
      mockReq.query = {};
      mockReq.body = '{"email":"test@example.com"}';

      fetchMock.mockResolvedValue(mockJsonResponse(201, { id: '1' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      expect(calledOptions.method).toBe('POST');
      expect(calledOptions.body).toBe('{"email":"test@example.com"}');
    });

    it('should not include body for GET requests', async () => {
      mockReq.method = 'GET';
      mockReq.query = {};

      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      expect(calledOptions.body).toBeUndefined();
    });

    it('should not include body for PUT with null body', async () => {
      mockReq.method = 'PUT';
      mockReq.query = {};
      mockReq.body = null;

      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      expect(calledOptions.body).toBeUndefined();
    });

    it('forwards request body for non-PUT/POST methods (PATCH with body)', async () => {
      // Audit pass-3: the body-forwarding gate was lifted from
      // ``PUT/POST`` to ``req.body != null`` to match ``api/admin.ts``.
      // Without this, a future PATCH or DELETE endpoint with a body
      // would silently drop the body and the backend would receive
      // an empty request.
      mockReq.method = 'PATCH';
      mockReq.query = {};
      mockReq.body = { displayName: 'Patched' };

      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      const [, fetchOptions] = fetchMock.mock.calls[0];
      expect(fetchOptions.method).toBe('PATCH');
      expect(fetchOptions.body).toBe(JSON.stringify({ displayName: 'Patched' }));
    });
  });

  describe('Response Handling', () => {
    it('should forward 200 with user data', async () => {
      mockReq.query = {};
      mockReq.headers = { authorization: 'Bearer token' };

      const userData = {
        id: 'abc123',
        email: 'user@example.com',
        displayName: 'Test User',
        givenName: 'Test',
        familyName: 'User',
      };

      fetchMock.mockResolvedValue(mockJsonResponse(200, userData));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(200);
      expect(mockRes.json).toHaveBeenCalledWith(userData);
    });

    it('should forward 401 when not authenticated', async () => {
      mockReq.query = {};

      fetchMock.mockResolvedValue(mockJsonResponse(401, { detail: 'Not authenticated' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(401);
      expect(mockRes.json).toHaveBeenCalledWith({ detail: 'Not authenticated' });
    });

    it('should forward 404 when user not found', async () => {
      mockReq.query = {};
      mockReq.headers = { authorization: 'Bearer token' };

      fetchMock.mockResolvedValue(mockJsonResponse(404, { detail: 'User not found' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(404);
      expect(mockRes.json).toHaveBeenCalledWith({ detail: 'User not found' });
    });

    it('should forward 500 from backend', async () => {
      mockReq.query = {};

      fetchMock.mockResolvedValue(mockJsonResponse(500, { detail: 'Internal server error' }));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(500);
      expect(mockRes.json).toHaveBeenCalledWith({ detail: 'Internal server error' });
    });

    it('should handle non-JSON responses by forwarding as error', async () => {
      mockReq.query = {};

      fetchMock.mockResolvedValue(mockTextResponse(502, '<html>Bad Gateway</html>', 'Bad Gateway'));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(502);
      expect(mockRes.json).toHaveBeenCalledWith({ error: '<html>Bad Gateway</html>' });
    });

    it('forwards 204 with an empty body (RFC 9110 §15.3.5)', async () => {
      // 204 (No Content) MUST NOT carry a body. forwardResponse short-
      // circuits on 204/304 with ``res.status(...).end()`` — the prior
      // behavior of wrapping in ``{ error: statusText }`` violated the
      // RFC and tripped strict HTTP clients.
      mockReq.query = {};

      fetchMock.mockResolvedValue(mockTextResponse(204, '', 'No Content'));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(204);
      expect(mockRes.end).toHaveBeenCalled();
      expect(mockRes.json).not.toHaveBeenCalled();
    });

    it('forwards 205 with an empty body (RFC 9110 §15.3.6)', async () => {
      // Audit pass-3: 205 Reset Content "MUST NOT generate content"
      // (RFC 9110 §15.3.6). forwardResponse's short-circuit was
      // previously gated to 204/304 only — a 205 would fall through
      // to the JSON branch and add a body that violates the contract.
      mockReq.query = {};

      fetchMock.mockResolvedValue(mockTextResponse(205, '', 'Reset Content'));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(205);
      expect(mockRes.end).toHaveBeenCalled();
      expect(mockRes.json).not.toHaveBeenCalled();
    });
  });

  describe('Error Handling', () => {
    it('should return a generic 502 without leaking the error on network error', async () => {
      mockReq.query = {};
      const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

      fetchMock.mockRejectedValue(new Error('ECONNREFUSED'));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(502);
      expect(mockRes.json).toHaveBeenCalledWith({ error: 'Upstream backend unavailable' });
      expect(JSON.stringify(vi.mocked(mockRes.json!).mock.calls)).not.toContain('ECONNREFUSED');
      expect(errorSpy).toHaveBeenCalledWith(
        '[api/users] Upstream fetch failed:',
        expect.any(Error)
      );
      errorSpy.mockRestore();
    });

    it('should handle non-Error exceptions', async () => {
      mockReq.query = {};
      const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

      fetchMock.mockRejectedValue('string error');

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(502);
      expect(mockRes.json).toHaveBeenCalledWith({ error: 'Upstream backend unavailable' });
      expect(JSON.stringify(vi.mocked(mockRes.json!).mock.calls)).not.toContain('string error');
      errorSpy.mockRestore();
    });

    it('should forward upstream status with no body when JSON response body is empty (e.g. 204)', async () => {
      mockReq.query = {};

      fetchMock.mockResolvedValue(mockJsonResponseWithBody(204, ''));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(mockRes.status).toHaveBeenCalledWith(204);
      expect(mockRes.end).toHaveBeenCalled();
      expect(mockRes.json).not.toHaveBeenCalled();
    });
  });

  describe('Backend URL Configuration', () => {
    it('should use BACKEND_API_URL env var when set (production host)', async () => {
      process.env.BACKEND_API_URL = 'https://api.production.railway.app';
      mockReq.query = {};
      mockReq.headers = { host: 'job-viz.vercel.app' };

      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        'https://api.production.railway.app/api/users',
        expect.any(Object)
      );
    });

    it('should fall back to localhost:8000 when env var not set', async () => {
      delete process.env.BACKEND_API_URL;
      mockReq.query = {};

      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('http://localhost:8000/api/users'),
        expect.any(Object)
      );
    });
  });

  describe('getBackendUrl Host header detection', () => {
    it('should use localhost:8000 when host is localhost, even with BACKEND_API_URL set', () => {
      process.env.BACKEND_API_URL = 'https://api.production.railway.app';
      const req = { headers: { host: 'localhost:3000' } } as unknown as VercelRequest;

      expect(getBackendUrl(req)).toBe('http://localhost:8000');
    });

    it('should use localhost:8000 when host is 127.0.0.1', () => {
      process.env.BACKEND_API_URL = 'https://api.production.railway.app';
      const req = { headers: { host: '127.0.0.1:3000' } } as unknown as VercelRequest;

      expect(getBackendUrl(req)).toBe('http://localhost:8000');
    });

    it('should use localhost:8000 when host is IPv6 loopback [::1]', () => {
      process.env.BACKEND_API_URL = 'https://api.production.railway.app';
      const req = { headers: { host: '[::1]:3000' } } as unknown as VercelRequest;

      expect(getBackendUrl(req)).toBe('http://localhost:8000');
    });

    it('should use BACKEND_API_URL when host is a production domain', () => {
      process.env.BACKEND_API_URL = 'https://api.production.railway.app';
      const req = { headers: { host: 'job-viz.vercel.app' } } as unknown as VercelRequest;

      expect(getBackendUrl(req)).toBe('https://api.production.railway.app');
    });

    it('should fall back to localhost:8000 when host is missing and no env var', () => {
      delete process.env.BACKEND_API_URL;
      const req = { headers: {} } as unknown as VercelRequest;

      expect(getBackendUrl(req)).toBe('http://localhost:8000');
    });

    it('should NOT treat localhost.evil.com as localhost', () => {
      // Regression: previously used host.startsWith('localhost') which matched
      // localhost.evil.com. Now requires exact hostname match.
      process.env.BACKEND_API_URL = 'https://api.production.railway.app';
      const req = {
        headers: { host: 'localhost.evil.com:443' },
      } as unknown as VercelRequest;

      expect(getBackendUrl(req)).toBe('https://api.production.railway.app');
    });
  });

  describe('Integration Scenarios', () => {
    it('should handle authenticated GET /api/users (get-or-create user)', async () => {
      mockReq.method = 'GET';
      mockReq.query = {};
      mockReq.headers = { authorization: 'Bearer eyJhbGciOiJSUzI1NiJ9.valid-token' };

      const userResponse = {
        id: 'abc-123',
        providerSubject: 'google-oauth2|12345',
        email: 'user@gmail.com',
        displayName: null,
        givenName: 'Test',
        familyName: 'User',
        pictureUrl: 'https://lh3.googleusercontent.com/photo.jpg',
        createdAt: '2026-04-12T00:00:00Z',
        updatedAt: '2026-04-12T00:00:00Z',
        isAdmin: false,
      };

      fetchMock.mockResolvedValue(mockJsonResponse(200, userResponse));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        'http://localhost:8000/api/users',
        expect.objectContaining({
          method: 'GET',
          headers: {
            Accept: 'application/json',
            'Content-Type': 'application/json',
            Authorization: 'Bearer eyJhbGciOiJSUzI1NiJ9.valid-token',
          },
        })
      );
      expect(mockRes.status).toHaveBeenCalledWith(200);
      expect(mockRes.json).toHaveBeenCalledWith(userResponse);
    });

    it('should handle authenticated PUT /api/users (update display name)', async () => {
      mockReq.method = 'PUT';
      mockReq.query = {};
      mockReq.headers = { authorization: 'Bearer eyJhbGciOiJSUzI1NiJ9.valid-token' };
      mockReq.body = { displayName: 'New Display Name' };

      const updatedUser = {
        id: 'abc-123',
        displayName: 'New Display Name',
        email: 'user@gmail.com',
      };

      fetchMock.mockResolvedValue(mockJsonResponse(200, updatedUser));

      await handler(mockReq as VercelRequest, mockRes as VercelResponse);

      expect(fetchMock).toHaveBeenCalledWith(
        'http://localhost:8000/api/users',
        expect.objectContaining({
          method: 'PUT',
          headers: {
            Accept: 'application/json',
            'Content-Type': 'application/json',
            Authorization: 'Bearer eyJhbGciOiJSUzI1NiJ9.valid-token',
          },
          body: '{"displayName":"New Display Name"}',
        })
      );
      expect(mockRes.status).toHaveBeenCalledWith(200);
      expect(mockRes.json).toHaveBeenCalledWith(updatedUser);
    });
  });
});

/**
 * The allowlist that closed the production `?path=` traversal.
 *
 * `legitimate` below is the whole of PROXIED_ROUTES in `api/users.ts`, and it
 * is the whole of what the SPA calls: `features/auth/authService.ts` (bare,
 * `visit`, `enabled-companies`, `email-preferences`), `features/savedFilters/savedFiltersApi.ts`
 * (the `saved-filters` family), `features/userCompanies/userCompaniesApi.ts`
 * (the `companies` family) and `features/userCompanies/customJobsClient.ts`
 * (`companies/jobs`). Three backend routers mount under `/api/users`, which is
 * why this is the widest of the five lists.
 */
runProxyAllowlistGuard({
  name: 'users',
  prefix: '/api/users',
  handler,
  legitimate: [
    ['', '/api/users'],
    ['visit', '/api/users/visit'],
    ['enabled-companies', '/api/users/enabled-companies'],
    ['email-preferences', '/api/users/email-preferences'],
    ['saved-filters', '/api/users/saved-filters'],
    ['saved-filters/keyword-lists', '/api/users/saved-filters/keyword-lists'],
    [['saved-filters', 'keyword-lists', 'kl-42'], '/api/users/saved-filters/keyword-lists/kl-42'],
    ['companies', '/api/users/companies'],
    ['companies/jobs', '/api/users/companies/jobs'],
    ['companies/u-abc123', '/api/users/companies/u-abc123'],
    ['companies/u-abc123/jobs', '/api/users/companies/u-abc123/jobs'],
  ],
  normalizes: ['/companies//jobs/', '/api/users/companies/jobs'],
  // Every dynamic route, with an id that needs encoding: a raw template splice
  // would hand `fetch` a literal space here, and only the exact string tells.
  encodes: [
    ['companies/u abc', 'https://backend.test/api/users/companies/u%20abc'],
    ['companies/u abc/jobs', 'https://backend.test/api/users/companies/u%20abc/jobs'],
    [
      'saved-filters/keyword-lists/kl 42',
      'https://backend.test/api/users/saved-filters/keyword-lists/kl%2042',
    ],
  ],
  methods: ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'],
});
