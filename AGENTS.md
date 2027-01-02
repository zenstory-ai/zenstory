# ZenStory agent guide

## Scope and working tree

ZenStory is a file-centred writing workbench: React/TypeScript/Vite in `apps/web`, FastAPI/SQLModel in `apps/server`, PostgreSQL and Redis in hosted environments, Prefect for material ingestion. Keep API handlers thin; use the owning service and existing patterns. Read `DESIGN.md` before changing the UI, and the nearest subsystem `AGENTS.md` before changing that subsystem (currently `apps/server/agent/AGENTS.md` for the writing agent: orchestration, tools, SSE stream and round billing).

Respect the user's latest scope. Protect uncommitted user work: inspect status first and use a clean isolated worktree when needed. Do not revert other agents' changes. Prefer small, reviewable batches; no new dependencies unless the user requests them. Preserve file-version concurrency, quota/refund accounting, private uploads, authentication, and SSE cancellation/ledger flush behavior.

## Environment and release rules

| Environment | Git source | Contract |
| --- | --- | --- |
| Local | Feature branch | Mock paid models and payments; use disposable test data. |
| Railway staging / Vercel Preview | `main` | Independent DB, Redis, upload storage, Prefect server/pool, JWT and credentials. Test authorized changes here first. |
| Railway / Vercel production | `release-production` | Promote an explicitly authorized release through a `prod-v*` tag after exact-source main CI and E2E pass. |

- A recurring check is read-only for the product and cloud: every three days inspect, update `zenstory-ai/geo`, and report conclusions, including unchanged results. Do not edit product code, merge its main, deploy either environment, restart services, change cloud configuration, or create release tags during a check. Record evidence and recommended fixes for a separately authorized development batch.
- Development authorization for staging does not authorize production. Never push directly to `release-production`, force a ref, deploy from a dirty checkout, or create a second deployment producer. Batch commits before pushing; reuse successful CI evidence and do not rerun unchanged passing workflows.
- Preview origins are `app-preview.zenstory.ai` and `geo-preview.zenstory.ai`; API is `staging-api-staging-a289.up.railway.app`. Keep Vercel login protection and `noindex`. Verify API routing to staging; never copy production secrets or user data into staging. Disable live models, OAuth and payments; tests must not incur model charges.
- Production origins are `zenstory.ai`, `app.zenstory.ai`, and `api.zenstory.ai`. Check provider source SHA and health separately from Git status. Health checks do not prove uninterrupted user sessions.
- Uploads, material originals and feedback screenshots live in private object storage (`UPLOAD_STORAGE_BACKEND=s3`); the production API mounts no volume (checked 2026-10-30), so a missing API volume is expected, not an incident. Do not move storage back to local disk or attach a volume without explicit scope. Any object migration copies and checks bytes before updating references; keep legacy reads for rollback. No automatic object deletion or SQLite compaction during checks.
- Before an authorized Prefect worker release, pause the target pool and drain active jobs. Confirm the replacement worker is online **and the old deployment is REMOVED** before resuming. Staging uses `zenstory-staging-pool`; production uses `zenstory-pool`. Register named deployments separately (Prefect 3.7.2 ignores pool overrides with `--all`).

See `docs/ops/release-ci-cd.md` for gates, drain windows, source receipts, and volume limitations. Do not automatically create or link Vercel projects from an unlinked directory; use verified project/environment IDs for cloud operations. Keep credentials and private receipts outside Git, and redact command output.

## Product invariants

- Free accounts have **3 AI messages per Beijing calendar day** and **12 lifetime AI messages total** in code and persisted plan data (`ai_conversations_per_day=3`, `ai_conversations_lifetime=12`). Daily reservations, refunds and Beijing-midnight resets remain account-scoped while lifetime usage never resets at midnight (Pro usage does not increment the free lifetime counter). The internal **¥5 daily cost backstop** is an operational safeguard: never display its amount, percentage or a second quota. Daily exhaustion presents the pause/reset-time/upgrade prompt; lifetime exhaustion (`ERR_QUOTA_AI_LIFETIME_EXCEEDED`) omits any reset time and presents the upgrade prompt. Preserve Pro rules.
- Free accounts on one trusted client IP (`get_client_ip`, IPv6 per /64) share **9 AI messages and at most 3 distinct accounts per Beijing day**, in the same database transaction as the account charge. It applies to every entry that charges an AI message, never to Pro, login, reading or export. Refusals use the neutral network copy with no counts, addresses or accusation; a missing or non-public address skips this rule only. Hosted Railway services need `TRUSTED_PROXY_HOPS=2` (measured; the default resolves the edge and would pool everyone), and these entries stay excluded from the production `/api` fallback rewrite (`apiFallbackExcludedPaths`).
- The free material trial is once per account, ever: the used mark commits with the job and is never refunded (dispatch failure, timeout, deletion included). It covers the first 3 complete chapters and at most 15,000 characters, checked at the API and again in the worker; invalid limits close it. A lifetime 1 CNY cost total (`usage_quota.material_trial_charged_units`) is reserved before every provider request and never reset. One trial account per trusted network per Beijing day, never released; never display the cost amount. A model call belongs to the job bound by `material_job_scope`, not the novel's latest job. Paid jobs keep their own rules.
- `REGISTRATION_BLOCKED_EMAIL_DOMAINS` (comma-separated, subdomains included) stops new accounts on those domains at every entry that creates an account or completes verification; existing verified accounts keep login, reset and reading. The list is operational data: configure it per environment, keep it out of Git. The public disposable-domain list (`apps/server/config/disposable_email_domains.txt`, refreshed only by `scripts/refresh_disposable_email_domains.py`) applies through the same check; `REGISTRATION_ALLOWED_EMAIL_DOMAINS` exempts a false positive from that public list only.
- `VECTOR_EMBEDDINGS_ENABLED=false` and `ASYNC_VECTOR_INDEX_ENABLED=false` remain the hosted baseline. Do not restart paid embedding/indexing work without explicit scope.
- Protect the latest unsaved editor draft before reload. Scope recovery by user/project/file; keep its server version token. A conflicting server version requires an explicit recovery choice, never an automatic overwrite. Storage failures must not falsely claim a draft is protected.
- Official skills (22 published official skills) are localized across all 9 supported UI locales (`zh`, `zh-TW`, `en`, `id`, `pt`, `es`, `ja`, `ko`, `vi`) through `apps/server/config/official_skill_translations.py`, keyed by the stored Simplified Chinese name. Any official catalog change (add, rename, publish/unpublish, rewrite a name or description, in the database or through `update_official_skill_content.py`) updates every locale table in `official_skill_translations.py` in the same batch; otherwise non-Simplified-Chinese readers see Simplified Chinese or outdated translations.
- `zenstory.ai` is the organization site by design (open-source projects, guides and workbench docs, with its own paper/ink identity; see `DESIGN.md`); creators are served by `app.zenstory.ai`, so do not re-target the organization site at novel writers. Preserve its reading experience. User-facing copy writes the brand as "ZenStory". Record actual search/activation/payment evidence in GEO; publishing code, IndexNow acceptance and traffic are not ranking, registration or revenue proof. Do not re-request unchanged Google indexing or generate bulk keyword pages during checks.

## Development and verification

### Agent semantic decisions

- Do not infer user intent, consent, clarification, continuation, task completion, agent/workflow selection, write authority, or requested scope from keyword lists, substring/exact-phrase matching, regular expressions, or message length/punctuation heuristics applied to natural-language user or assistant text. Do not add more phrases or synonyms to patch these decisions.
- Interpret natural-language intent through the model and its validated structured contract. Enforce permissions, scope, and completion against application state, current-request constraints, and actual execution/artifact evidence; model prose or a self-reported status is not proof of authorization or delivery. Do not add a separate classifier call or framework by default.
- Explicit UI actions may use a defined structured request contract, but the server must validate its source and current scope. A stale action flag must not override an edited message or turn an earlier write permission into authority for a new request.
- Bounded syntax operations remain valid: JSON/schema and state-enum validation, documented machine-protocol parsing, path/identifier checks, exact edit anchors, version/concurrency checks, and presentation formatting. They must not be repurposed to guess natural-language meaning or expand authority. Parsing a completion tag alone does not prove the requested work was delivered.
- By recorded decision, the single loop agent has no server-side read-only or scope gate ([single-loop agent, decision 6](.agents/notes/implemented/architecture/2026-11-16-single-loop-agent.md)): the model interprets the current request’s reasonable scope, and changes stay recoverable through durable edit operations, version history and deletion batches. Authorship is context, not a write-permission gate. See [recoverable agent edits](.agents/notes/implemented/feature/2026-11-19-recoverable-agent-edits.md). [Direct AI edits](.agents/notes/implemented/feature/2026-11-18-direct-ai-edits.md) remove mandatory chat diff review while retaining unsaved-draft and version-conflict protection.
- Existing semantic shortcuts are migration work, not an exception for new code. Replace them in bounded, regression-tested changes; do not simply delete read-only, content, terminal-state, or billing guards. Preserve compatible success paths, actual usage, and safe manual retry without silently broadening scope.

Use the existing installed runtime and root pnpm lockfile. Typical commands:

```sh
# Frontend (from repository root)
pnpm --dir apps/web dev
pnpm --dir apps/web exec vitest run <affected-test-files>
pnpm --dir apps/web lint
pnpm --dir apps/web lint:tokens
pnpm --dir apps/web lint:i18n-keys
pnpm --dir apps/web build:typecheck

# Backend (from apps/server, with the project virtualenv active)
python main.py
pytest <affected-tests> -q --no-cov
ruff check agent/ api/ services/
alembic upgrade head  # local/disposable test DB only unless separately authorized
```

For behavior changes, first add a meaningful regression when coverage is missing, then implement and run targeted tests. Run relevant lint/typecheck/build and required CI. For cross-service storage/reload changes, also exercise real staging with synthetic users/files, outage/conflict cases, and byte/hash verification; do not substitute mocked tests for runtime proof. Keep validation claims tied to the final source SHA; report any gap. No automatic retry of generation POSTs or paid-provider calls.

For cleanup, write a bounded cleanup plan before editing, preserve behavior with regression coverage, prefer deletion/reuse, and keep writer/reviewer passes separate. Do not add tests that merely mirror a reversible text edit. Finish when the requested behavior and required checks pass.

## Decision notes

Before non-trivial behavior, architecture, wire/storage/config, process or test-strategy changes, search `.agents/notes/` for the owning decision. Update its facts or draft a note under `proposed/` and move it to `implemented/` with the code. Mechanical edits need no note.

Use `.agents/notes/{proposed,implemented,rejected}/{feature,bug-fix,simplification,architecture,process,testing}/yyyy-mm-dd-topic.md`. Write notes in Chinese with English headings: `## Problem`, `## Decision` (implemented facts) or `## Proposal`, `## Alternatives considered`, and `## Consequences` (benefits and costs). Give each actually considered alternative its strongest argument before explaining rejection. A reversal gets a new linked note; do not rewrite an old note into the opposite decision. No INDEX.md or dated decision log in DESIGN.md.
