import type { Job } from '../../types';
import type { BackendJobListing } from '../../api/types';
import { APIError } from '../../api/types';
import { transformBackendJob } from '../../api/transformers/backendScraperTransformer';
import { logger } from '../../lib/logger';

/**
 * Requests for a signed-in user's own private boards.
 *
 * `GET /api/jobs` is unauthenticated and always excludes `visibility='user'`
 * companies, so these boards need a separate, authenticated request.
 */

/** Owner-scoped jobs for ONE board: `/api/users/companies/{id}/jobs`. */
const MY_COMPANY_JOBS_URL = (companyId: string) =>
  `/api/users/companies/${encodeURIComponent(companyId)}/jobs`;

/**
 * Whether `companyId` is a user-added board rather than one of the curated
 * compile-time companies.
 *
 * The backend mints these as `u-<base36>` (`new_custom_company_id`), and the
 * shape is the ONLY signal available downstream: by the time a row reaches the
 * Recent selectors its `custom:` source-id namespace has already been stripped
 * to the runtime id the rest of the custom-company UI keys on.
 */
export function isCustomCompanyId(companyId: string): boolean {
  return /^u-[0-9a-z]+$/.test(companyId);
}

/**
 * EVERY OPEN job on ONE of the caller's own boards, for the Company Hiring
 * Trends page (`/companies?company=u-<id>`).
 *
 * `token` is a REQUIRED non-null string, so "signed out means no request" is a
 * type error rather than a runtime check a later edit could drop. The endpoint
 * checks ownership BEFORE it reads anything and answers 403 to a non-owner, so
 * authorization does not depend on this client behaving.
 *
 * **Status parity with the public path.** `backendScraperClient` asks
 * `/api/jobs` for `status=OPEN`; this endpoint takes no `status` parameter and
 * returns every status by design (its other consumer, the private trend page,
 * wants closed rows too). Filtering here keeps the two halves of the companies
 * page counting the same thing, because custom jobs do get closed.
 */
export async function fetchMyCompanyJobs(
  token: string,
  companyId: string,
  options: { signal?: AbortSignal } = {}
): Promise<Job[]> {
  const url = MY_COMPANY_JOBS_URL(companyId);

  let rows: BackendJobListing[];
  try {
    const response = await fetch(url, {
      signal: options.signal,
      headers: {
        Accept: 'application/json',
        Authorization: `Bearer ${token}`,
      },
    });

    if (!response.ok) {
      const retryable = response.status >= 500 || response.status === 429;
      throw new APIError(
        `Custom company jobs API error: ${response.statusText || response.status}`,
        response.status,
        'backend-scraper',
        retryable
      );
    }

    rows = await response.json();
  } catch (error) {
    logger.error('[Custom Jobs Client] Company jobs fetch error:', error);
    if (error instanceof APIError) throw error;
    throw new APIError(
      `Failed to fetch custom company jobs: ${(error as Error).message}`,
      undefined,
      'backend-scraper',
      true
    );
  }

  return rows
    .filter((row) => row.status === 'OPEN')
    .map((row) => transformBackendJob(row, companyId));
}
