"""
Meta Jobs scraper package.

Scrapes metacareers.com by sniffing the single GraphQL response its listings
SPA hydrates from — the whole ~890-job catalogue arrives in one shot, so there
is no pagination and no detail-fetch phase. Selection is by payload SHAPE
(``all_jobs`` / ``featured_jobs`` arrays), never by the operation/container
name, which Meta has renamed before.
"""
