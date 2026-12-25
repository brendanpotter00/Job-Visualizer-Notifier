import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import type { VercelRequest, VercelResponse } from '@vercel/node';
import handler from '../../../../../../api/features';
import { runProxyAllowlistGuard } from './proxyAllowlistGuard';
import { getBackendUrl } from '../../../../../../api/_utils/backendUrl';

function mockJsonResponse(status: number, body: unknown) {
  const serialized = JSON.stringify(body);
  return {
    status,
    headers: { get: (key: string) => (key === 'content-type' ? 'application/json' : null) },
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

describe('/api/features serverless function', () => {
  let mockReq: Partial<VercelRequest>;
  let mockRes: Partial<VercelResponse>;
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    mockReq = { method: 'GET', query: {}, headers: {}, body: undefined };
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

  describe('Path Parsing', () => {
    it('404s a bare feature id — not a backend route', async () => {
      // Was "should handle single path segment", asserting the proxy forwarded
      // `/api/features/resume-match-ai`. The backend has no such route; the
      // only sub-path it declares is `{feature_id}/upvote`. Forwarding a
      // shape the backend does not serve is what the allowlist removes.
      mockReq.query = { path: 'resume-match-ai' };
      await handler(mockReq as VercelRequest, mockRes as VercelResponse);
      expect(mockRes.status).toHaveBeenCalledWith(404);
      expect(fetchMock).not.toHaveBeenCalled();
    });

    it('should forward query parameters', async () => {
      mockReq.query = { path: ['resume-match-ai', 'upvote'], foo: 'bar' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));
      await handler(mockReq as VercelRequest, mockRes as VercelResponse);
      const calledUrl = fetchMock.mock.calls[0][0] as string;
      const url = new URL(calledUrl);
      expect(url.searchParams.get('foo')).toBe('bar');
    });
  });

  describe('Authorization Header Forwarding', () => {
    it('should not include Authorization header when absent (anonymous GET allowed)', async () => {
      mockReq.query = {};
      mockReq.headers = {};
      fetchMock.mockResolvedValue(mockJsonResponse(200, { features: [] }));
      await handler(mockReq as VercelRequest, mockRes as VercelResponse);
      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      const headers = calledOptions.headers as Record<string, string>;
      expect(headers).not.toHaveProperty('Authorization');
    });
  });

  describe('Request Body Forwarding', () => {
    it('should forward JSON body for POST requests', async () => {
      mockReq.method = 'POST';
      mockReq.query = { path: ['resume-match-ai', 'upvote'] };
      mockReq.body = { note: 'test' };
      mockReq.headers = { authorization: 'Bearer token123' };
      fetchMock.mockResolvedValue(
        mockJsonResponse(200, { featureId: 'resume-match-ai', upvoteCount: 1, hasUpvoted: true })
      );
      await handler(mockReq as VercelRequest, mockRes as VercelResponse);
      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      expect(calledOptions.method).toBe('POST');
      expect(calledOptions.body).toBe('{"note":"test"}');
    });

    it('should forward string body for POST requests', async () => {
      mockReq.method = 'POST';
      mockReq.query = { path: ['resume-match-ai', 'upvote'] };
      mockReq.body = '{"note":"x"}';
      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));
      await handler(mockReq as VercelRequest, mockRes as VercelResponse);
      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      expect(calledOptions.method).toBe('POST');
      expect(calledOptions.body).toBe('{"note":"x"}');
    });

    it('should not include body for POST with null body', async () => {
      mockReq.method = 'POST';
      mockReq.query = { path: ['resume-match-ai', 'upvote'] };
      mockReq.body = null;
      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));
      await handler(mockReq as VercelRequest, mockRes as VercelResponse);
      const calledOptions = fetchMock.mock.calls[0][1] as RequestInit;
      expect(calledOptions.body).toBeUndefined();
    });

    it('forwards request body for non-PUT/POST methods (PATCH with body)', async () => {
      // Audit pass-3: parity with ``api/admin.ts`` — the body-forwarding
      // gate is lifted from ``PUT/POST`` to ``req.body != null`` so a
      // future PATCH or DELETE endpoint with a body doesn't silently
      // drop the body upstream.
      mockReq.method = 'PATCH';
      mockReq.query = { path: ['some-feature', 'upvote'] };
      mockReq.body = { vote: 'up' };
      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));
      await handler(mockReq as VercelRequest, mockRes as VercelResponse);
      const [, fetchOptions] = fetchMock.mock.calls[0];
      expect(fetchOptions.method).toBe('PATCH');
      expect(fetchOptions.body).toBe(JSON.stringify({ vote: 'up' }));
    });
  });

  describe('Response Handling', () => {
    it('should handle non-JSON responses by forwarding as error', async () => {
      mockReq.query = {};
      fetchMock.mockResolvedValue(mockTextResponse(502, '<html>Bad Gateway</html>', 'Bad Gateway'));
      await handler(mockReq as VercelRequest, mockRes as VercelResponse);
      expect(mockRes.status).toHaveBeenCalledWith(502);
      expect(mockRes.json).toHaveBeenCalledWith({ error: '<html>Bad Gateway</html>' });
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
        '[api/features] Upstream fetch failed:',
        expect.any(Error)
      );
      errorSpy.mockRestore();
    });
  });

  describe('Backend URL Configuration', () => {
    it('should fall back to localhost:8000 when env var not set', async () => {
      delete process.env.BACKEND_API_URL;
      mockReq.query = {};
      fetchMock.mockResolvedValue(mockJsonResponse(200, {}));
      await handler(mockReq as VercelRequest, mockRes as VercelResponse);
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('http://localhost:8000/api/features'),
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

    it('should use BACKEND_API_URL when host is a production domain', () => {
      process.env.BACKEND_API_URL = 'https://api.production.railway.app';
      const req = { headers: { host: 'job-viz.vercel.app' } } as unknown as VercelRequest;
      expect(getBackendUrl(req)).toBe('https://api.production.railway.app');
    });
  });

  describe('Integration Scenarios', () => {
    it('should handle anonymous GET /api/features (no Authorization header)', async () => {
      mockReq.method = 'GET';
      mockReq.query = {};
      mockReq.headers = {};
      const body = {
        features: [
          {
            id: 'resume-match-ai',
            title: 'AI resume matching notifications',
            description: '...',
            createdAt: '2026-04-12T00:00:00Z',
            upvoteCount: 0,
            hasUpvoted: false,
          },
        ],
      };
      fetchMock.mockResolvedValue(mockJsonResponse(200, body));
      await handler(mockReq as VercelRequest, mockRes as VercelResponse);
      expect(fetchMock).toHaveBeenCalledWith(
        'http://localhost:8000/api/features',
        expect.objectContaining({
          method: 'GET',
          headers: {
            Accept: 'application/json',
            'Content-Type': 'application/json',
          },
        })
      );
      expect(mockRes.status).toHaveBeenCalledWith(200);
      expect(mockRes.json).toHaveBeenCalledWith(body);
    });

    it('should handle authenticated POST /api/features/:id/upvote (forwards Authorization)', async () => {
      mockReq.method = 'POST';
      mockReq.query = { path: ['resume-match-ai', 'upvote'] };
      mockReq.headers = { authorization: 'Bearer eyJhbGciOiJSUzI1NiJ9.valid-token' };
      mockReq.body = undefined;
      const upvoteResponse = {
        featureId: 'resume-match-ai',
        upvoteCount: 1,
        hasUpvoted: true,
      };
      fetchMock.mockResolvedValue(mockJsonResponse(200, upvoteResponse));
      await handler(mockReq as VercelRequest, mockRes as VercelResponse);
      expect(fetchMock).toHaveBeenCalledWith(
        'http://localhost:8000/api/features/resume-match-ai/upvote',
        expect.objectContaining({
          method: 'POST',
          headers: {
            Accept: 'application/json',
            'Content-Type': 'application/json',
            Authorization: 'Bearer eyJhbGciOiJSUzI1NiJ9.valid-token',
          },
        })
      );
      expect(mockRes.status).toHaveBeenCalledWith(200);
      expect(mockRes.json).toHaveBeenCalledWith(upvoteResponse);
    });
  });
});

/**
 * The allowlist that closed the production `?path=` traversal.
 *
 * The backend `features` router declares `GET ""` and
 * `POST|DELETE "/{feature_id}/upvote"`; `features/features/featuresApi.ts`
 * calls exactly those two. A bare feature id is NOT a route and is not
 * allowlisted, even though the old proxy forwarded it.
 */
runProxyAllowlistGuard({
  name: 'features',
  prefix: '/api/features',
  handler,
  legitimate: [
    ['', '/api/features'],
    ['resume-match-ai/upvote', '/api/features/resume-match-ai/upvote'],
    [['resume-match-ai', 'upvote'], '/api/features/resume-match-ai/upvote'],
  ],
  normalizes: ['/resume-match-ai//upvote/', '/api/features/resume-match-ai/upvote'],
  // `:id/upvote` with an id that needs encoding: a raw template splice would
  // hand `fetch` a literal space here, and only the exact string tells.
  encodes: [
    ['resume match/upvote', 'https://backend.test/api/features/resume%20match/upvote'],
    [['é-feature', 'upvote'], 'https://backend.test/api/features/%C3%A9-feature/upvote'],
  ],
  methods: ['GET', 'POST', 'DELETE'],
});
