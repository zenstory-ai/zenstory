# Contributing to ZenStory

ZenStory is an AI-assisted writing workbench with a React frontend and FastAPI backend in one repository.

## Development Setup

### Prerequisites

- Node.js 20.19+ (or 22.12+)
- Python 3.12 or 3.13 (CI and Docker use 3.13)
- PostgreSQL 15+ (SQLite is not supported)
- pnpm 10 (CI uses 10.29.3); use the root workspace lockfile

### Backend

```bash
cd apps/server
python3 -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env: set DEEPSEEK_API_KEY and point DATABASE_URL at your local PostgreSQL instance
```

### Frontend

```bash
cd apps/web
pnpm install
cp .env.example .env.local
```

### Running Both Services

Use two terminals:

```bash
# Terminal 1 — Backend (port 8000)
cd apps/server && source venv/bin/activate && python3 main.py

# Terminal 2 — Frontend (port 5173)
cd apps/web && pnpm dev
```

Registration needs an invite code by default, and email sign-up needs Redis plus a Resend key to deliver the verification code. For a local account, create a verified admin instead:

```bash
cd apps/server && source venv/bin/activate
# use your own email and a password of at least 12 characters
export ZENSTORY_ADMIN_EMAIL=you@example.com
read -r -s ZENSTORY_ADMIN_PASSWORD
export ZENSTORY_ADMIN_PASSWORD
python scripts/create_admin.py
unset ZENSTORY_ADMIN_PASSWORD
```

## Code Style

- **Backend**: Follow PEP 8. We use [ruff](https://docs.astral.sh/ruff/) for linting and formatting.
- **Frontend**: We use ESLint with TypeScript rules. Run `pnpm lint` to check.
- Keep route handlers thin — delegate business logic to the `services/` layer.

## Pull Request Process

1. Fork the repository and create a branch from `main`.
2. Make your changes with clear, focused commits.
3. Ensure CI passes (lint, type-check, build).
4. Open a pull request against `main` with a description of the change and motivation.

## Testing

- **Backend**: `make test` or `pytest` from `apps/server/`. See `apps/server/tests/README.md` for details.
- **Frontend unit tests**: `pnpm run test:run` from `apps/web/`.
- **Frontend E2E**: `pnpm run test:e2e` from `apps/web/`. See `apps/web/e2e/README.md` for setup.

## Commit Messages

Use [Conventional Commits](https://www.conventionalcommits.org/) style:

```
feat: add character relationship graph
fix: resolve draft auto-save race condition
docs: update API endpoint descriptions
chore: upgrade dependencies
```

## License

By contributing, you agree that your contributions will be licensed under the [GNU AGPL-3.0](LICENSE) (contributions to `apps/cli` under the [MIT License](apps/cli/LICENSE)), and you grant ZenStory a perpetual, irrevocable, worldwide, royalty-free right to also distribute your contributions under other license terms, including commercial licenses.
