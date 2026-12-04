# Development and maintenance scripts

Run these commands from the repository root. Use Node.js 20.19+ or 22.12+ and pnpm 10 (CI uses 10.29.3); the backend uses a Python 3.12 or 3.13 project environment. Keep the root `pnpm-lock.yaml` as the workspace lockfile.

## Choose an entry point

| Directory | Purpose |
| --- | --- |
| `ci/` | Local lint/test/browser orchestration and release-control checks |
| `quality/` | Selected static and translation checks |
| `wait-for-services.sh` | Check local test-service readiness |

## Local checks

```bash
# Lint and tests, using Docker test services
pnpm gate

# Lint and tests in SQLite mode
pnpm gate:lite

# Include browser checks (uses Docker)
pnpm gate:e2e

# Local browser smoke, with managed SQLite backend/frontend
pnpm e2e:zenstory:local
```

The local runner and GitHub workflows cover different scopes. Before using the runner, read the [CI guide](ci/README.md): some modes write backend test environment files or replace `.env`, and Lite E2E starts fresh servers on ports 8000/5173. Use an isolated test checkout. Production releases follow [the release contract](../docs/ops/release-ci-cd.md).

## Docker Compose

Deployment setup and data locations are described in [Docker Compose](../docs/docker-compose.md).

## Quality checks

See [quality commands](quality/README.md) for CSS-token and i18n checks, and [optional act usage](ci/README-LOCAL-CI.md) for local workflow execution.
