# Contributing to OpenSmith

Thanks for helping build OpenSmith. This project values reliable ingestion,
clear data semantics, and an approachable self-hosted developer experience.

**Release status:** v0.1.1 is a **hardened Release Candidate** for controlled
pilot / private evaluation; public-release GO is **NO_GO** (independent
third-party penetration testing, public CA/domain HTTPS, remote GitHub Actions
execution and legal/trademark approval are incomplete). Public verification
materials are in [release/v0.1.1/README.md](release/v0.1.1/README.md).

## Ground rules

- Be respectful and constructive. Assume good intent; review the code and the
  evidence, not the contributor.
- Open an issue before a large behavioural change or a new subsystem.
- Never include real API keys, customer trace payloads, credentials, or
  personal data in issues, tests, fixtures, commits, or screenshots.
- Do not copy code, docs, branding, or assets from other projects. OpenSmith
  is original work; third-party dependencies and assets must have compatible
  licenses and be recorded in `THIRD_PARTY_NOTICES.md`.
- Discuss security vulnerabilities privately with maintainers rather than
  opening a public issue with exploit details. See `SECURITY.md`.

## Development setup

Prerequisites: Docker with Compose v2, Python 3.11+ (3.12 recommended for
backend parity), Node.js 22+ for the frontend/SDK, PostgreSQL 16 (or use the
Compose `postgres` service).

```bash
cp .env.example .env
# replace OPENSMITH_SECRET_KEY and POSTGRES_PASSWORD with random values
docker compose up -d --build
# Web: http://localhost:8080  API: http://127.0.0.1:8000/api/v1
```

On Windows PowerShell, `./scripts/quickstart.ps1` creates `.env` with random
secrets and builds/starts the stack if `.env` does not exist.

### Backend

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate    POSIX: source .venv/bin/activate
pip install -r requirements-dev.txt
# Start PostgreSQL (example uses Compose; any PostgreSQL 16 works)
docker compose -f ../docker-compose.yml up -d postgres
# The test suite drops/recreates the `public` schema of this database and runs
# Alembic against it. Point it at a dedicated test database, never your data DB.
export TEST_DATABASE_URL=postgresql+psycopg://opensmith:<password>@127.0.0.1:55432/opensmith_test
pytest
```

Apply migrations for local development with
`alembic upgrade head`; the API container does this automatically on start.
Never edit an applied migration in a shared environment — add a new revision.

### Frontend

```bash
cd frontend
npm ci
npm run dev          # proxy /api to http://127.0.0.1:8000 by default (VITE_API_PROXY_TARGET)
npm run test
npm run build
```

For a non-default API port, set `VITE_API_PROXY_TARGET`.

### SDKs

```bash
cd sdks/python
python -m venv .venv && . .venv/Scripts/activate   # POSIX: source .venv/bin/activate
pip install -e ".[dev]"
pytest

cd ../typescript
npm ci
npm run build
npm test
```

The Python and TypeScript SDKs must stay wire-compatible with
`docs/API.md` and each other; update `sdks/PROTOCOL_CONFORMANCE.md` for any
protocol change. Breaking changes require a new `data_format_version`.

## Making a change

1. Open or reference an issue; keep changes focused.
2. Add or update tests for the behaviour (backend tests use real PostgreSQL;
   SDK tests must not depend on a live external service).
3. Update `docs/API.md` for any contract change and `CHANGELOG.md` under
   "Unreleased".
4. Run the relevant checks:
   - backend: `pytest`, migration upgrade/downgrade check;
   - frontend: `npm run typecheck`, `npm test`, `npm run build`;
   - SDKs: tests + build (and real ingestion when a stack is available);
   - full stack: `tests/e2e` and update the public docs/verification notes when
     data semantics or release materials change.
5. Describe test evidence in the pull request (commands + results), and call
   out anything not run.

## Schema and protocol changes

- Add an Alembic migration; avoid destructive column changes without a
  documented upgrade path and backup note.
- Keep `data_format_version` additive. Never repurpose an existing field.
- Ingestion changes must preserve idempotency and out-of-order semantics;
  explain any effect on retries, batching or OTLP mapping.
- Trace is derived: do not add write paths that let trace state diverge from
  runs without an explicit reconciliation design.

## Testing evidence and release discipline

- Every PASS must be backed by a command or artifact. Never mark an unexecuted
  test as PASS; use `NOT_RUN`, `PASS_WITH_RESERVATIONS`, or `FAIL` honestly.
- Record test evidence in the pull request; raw internal audit records and
  evidence are not part of the public repository.
- Release preparation includes updating the public verification bundle
  ([release/v0.1.1/README.md](release/v0.1.1/README.md)), third-party notices
  ([deploy/notices/THIRD_PARTY_NOTICES.md](deploy/notices/THIRD_PARTY_NOTICES.md)),
  dependency/license review, secret scan, and a backup/restore check.
- Version tags, releases, package publication, and pushing require explicit
  maintainer authorization. Do not assume a remote URL authorizes a push.

## License

By contributing, you agree that your contributions are licensed under the
Apache License 2.0 (`LICENSE`). No contributor license agreement is required
for v0.1.1.
