# onesecondswe

A job board that pulls software engineering postings directly from company ATS systems — Greenhouse, Lever, Ashby, Gem, and Workday — plus custom scrapers for Google, Apple, Microsoft, Amazon, and TikTok.

## Prerequisites

- Docker, Node.js 22.13+ and Python 3.13+ ([details](docs/LOCAL-SETUP.md#prerequisites))

## Quick Start

```bash
./local up
```

It installs what is missing, builds a database with about 5,000 real jobs, starts the backend and the frontend, and prints their addresses. No keys or accounts needed. Signing in, pulling a job board and everything else it can do: [docs/LOCAL-SETUP.md](docs/LOCAL-SETUP.md).

## Running Scrapers

Scrapers pull job listings from company career sites into JSON or a database. Run `./local up` once for the Python environment, then `source .venv/bin/activate`. To try one against the local app: `./local run scraper apple`.

```bash
# Google (default)
python scripts/run_scraper.py

# Apple or Microsoft
python scripts/run_scraper.py --company apple
python scripts/run_scraper.py --company microsoft

# All companies at once
python scripts/run_scraper.py --company all

# Include full job details (slower — scrapes each job page)
python scripts/run_scraper.py --company google --detail-scrape

# Quick test (5 jobs, visible browser, verbose)
python scripts/run_scraper.py --max-jobs 5 --no-headless -v

# Database mode (PostgreSQL)
python scripts/run_scraper.py --company google \
  --db-url postgresql://user:pass@localhost:5432/jobscraper

# Incremental update (only new jobs — requires prior full scrape)
python scripts/run_scraper.py --company google \
  --db-url postgresql://user:pass@localhost:5432/jobscraper --incremental
```

See `scripts/README.md` for the full list of CLI options, output format, and troubleshooting.

## Commands

| Command | Description |
| --- | --- |
| `./local up` / `./local down` | Start and stop the app |
| `npm run build` | Production build |
| `npm test` | Run tests |
| `npm run type-check` | TypeScript type checking |
| `npm run lint` | ESLint |
| `npm run format` | Prettier |

## Repo Structure

```
src/frontend/      React SPA (TypeScript, Redux Toolkit, MUI, Recharts)
src/backend/api/   FastAPI backend (Python, PostgreSQL)
scripts/           Python scrapers (Playwright)
api/               Vercel serverless functions (ATS API proxies)
```

See `AGENTS.md` for architecture details.
