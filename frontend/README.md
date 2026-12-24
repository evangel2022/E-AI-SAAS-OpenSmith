# OpenSmith Web Console

Dark-first, self-hosted observability UI for LLM traces, runs, threads, feedback,
token usage and estimated cost. React + TypeScript + Vite, talking **only to the
real OpenSmith HTTP API** under `/api/v1` (see [docs/API.md](../docs/API.md)).
No static mock data ships in production code; fixtures live in `src/test/**`
only and are injected at the `fetch` layer.

This package is the web frontend only; DeepSeek Harness is the sole AI execution
engine behind the product.

## Stack

| Concern | Choice |
|---|---|
| UI | React 19, TypeScript 5.7, Vite 6 |
| Styling | Tailwind CSS 3.4 + CSS custom-property tokens (dark default, light supported) |
| Components | shadcn/ui-inspired accessible primitives on Radix (Dialog, DropdownMenu, Tabs, Tooltip, Switch) + native elements |
| Icons / charts | lucide-react; Recharts (area trend, latency histogram) + custom SVG logomark and bars |
| Routing | react-router-dom v6 (history fallback via nginx) |
| Fonts | Bundled `@fontsource-variable/inter` + `@fontsource-variable/jetbrains-mono` — no CDN |
| Tests | Vitest + jsdom + Testing Library + user-event + stateful fake API at the `fetch` layer |

Branding is original: the hexagonal "forge" logomark, OpenSmith wordmark and all
UI surfaces were designed for OpenSmith. No assets are copied from LangSmith or
any other product.

## Prerequisites

- Node.js **22+** (developed on Node 26, npm 11; Docker builds on Node 22)
- npm (uses committed `package-lock.json`)
- Docker + BuildKit for the image; the API must be reachable as `api:8000` on
  the Compose network (root compose is owned by the project lead; none here)

## Scripts

Run from `frontend/`:

```bash
npm ci                 # reproducible install from package-lock.json
npm run dev            # Vite dev server, http://localhost:5173, /api proxied
npm run typecheck      # tsc --noEmit
npm run test:run       # Vitest single run (CI)
npm test               # Vitest watch mode
npm run build          # tsc --noEmit && vite build → dist/
npm run preview        # serve built dist/ (no /api proxy)
```

### Dev API proxy

Vite proxies `/api/*` so cookies are same-origin in development:

```bash
npm run dev                                   # → http://127.0.0.1:8000 (default)
VITE_API_PROXY_TARGET=http://127.0.0.1:18000 npm run dev   # acceptance environment override
```

Set `VITE_API_PROXY_TARGET` in the shell or `.env.local`. The default targets
the standard Compose API port (`127.0.0.1:8000`); the acceptance environment
overrides it to `http://127.0.0.1:18000`.

### Auth & CSRF

1. On boot the app calls `GET /meta`, then `GET /auth/me` unless first-run setup
   is required. `bootstrap_required` sends every route to `/bootstrap`.
2. Bootstrap calls `POST /auth/bootstrap`, then `POST /auth/login` (bootstrap
   does not create a session by itself).
3. Every request uses `credentials: 'include'` and relative `/api/v1`.
4. For unsafe methods (`POST`, `PATCH`, `PUT`, `DELETE`) the wrapper mirrors the
   readable `opensmith_csrf` cookie into `X-CSRF-Token`. The pure helper
   `buildCsrfHeaders()` is unit-tested.
5. Any `401` on an authenticated request clears the session, shows a "session
   expired" toast and routes to `/login` with the return path preserved. Login
   and the session probe opt out of the global handler; this redirect is tested.

Full API keys are never stored in browser storage, logs or URLs. The one-time
reveal dialog is the only place a full key exists in memory, and it is cleared
on dismissal.

## Routes & pages

| Route | Page | Highlights |
|---|---|---|
| `/bootstrap` | First-run setup | First admin + organization + default workspace, then signs in |
| `/login` | Sign in | Validation, 401/429/network messaging, returns to `from` |
| `/` | Dashboard | Range 24h/7d/30d/all, project filter, metric cards (traces, runs, success/error rate, avg/P50/P95 latency, tokens, est. cost + unpriced), interactive trend for traces/runs/error rate/latency/tokens/cost, model distribution, cumulative latency histogram, recent runs, data-quality methodology |
| `/traces` | Trace Explorer | Debounced search, status, run type, exact model, thread ID, time presets + custom, URL-synced filters, pagination + page size, reset, deep link from project cards, empty/loading/error states |
| `/traces/:traceId?project_id=&run=` | Trace Detail | Header + copyable ID, tags/metadata; client-built run tree (indent, expand/collapse, keyboard nav, timing bars, type icons, orphan/cycle markers); inspector tabs Overview / Inputs / Outputs / Error / Events / Metadata / Usage & cost / Feedback; feedback submit + list (+ admin delete) |
| `/threads` | Threads | Search + pagination; thread cards with trace/run counts, last activity |
| `/threads/:threadId?project_id=` | Thread Detail | Metadata, chronological trace timeline with runs, token/cost aggregates, feedback, links to trace/explorer |
| `/projects` | Projects | Create/edit/archive/reactivate; retention; isolation context; owner/admin actions disabled and explained for members |
| `/api-keys` | API Keys | Project selector; masked keys; create → one-time reveal; rotate → new key once; revoke; role-gated |
| `/settings?section=…` | Settings | Profile name, change password, organization rename + members, theme, platform/OTLP/limits, NDJSON export, typed-slug deletion, retention explanation |
| `*` | 404 | Recovery links; top-level error boundary for render failures |

Stable E2E hooks: page `<h1>` carries `data-testid="page-title"`; nav links are
`nav-dashboard`, `nav-traces`, `nav-threads`, `nav-projects`, `nav-api-keys`,
`nav-settings`; workflows expose accessible names plus test ids (trace rows,
run-tree nodes, tabs, forms, dialogs, toasts, reveal/delete inputs).

### Project scope

The sidebar project switcher persists `localStorage["opensmith.project"]`
(`"all"` aggregates every readable project). Dashboard, Trace Explorer and
Threads use it for `project_id`; trace/thread detail links carry an explicit
`project_id` because those endpoints resolve project-scoped IDs.
`/traces?project=<id>` (from project cards) selects that scope once. If a detail
URL has no `project_id` while scope is "All projects", the page asks for a
project instead of guessing.

### Theme

Dark is the default. The top-bar toggle and Settings → Appearance switch to
light; the choice persists in `localStorage["opensmith.theme"]`.
`public/theme-init.js` applies it before first paint — an external file (not an
inline script), so CSP stays at `script-src 'self'`.

### Honest numbers

- Nullable metrics (`success_rate`, `error_rate`, latency percentiles, cost) show
  `—` when null; never fabricated as zero.
- Cost is labelled **estimate only** everywhere. Unpriced runs are excluded from
  the cost sum and counted; per-run cost shows the API's unpriced reason.
- Rates are 0–1 fractions from the API and rendered as percentages.
- Dashboard `data_quality` bases/notes appear under "How these numbers are calculated".
- Orphan runs (missing parent) surface as roots with an `orphan` marker and a
  notice; they nest automatically when the parent arrives.

## Testing

```bash
npm run test:run
```

`src/test/fakeApi.ts` is a stateful in-memory fake of the documented API,
installed at the `fetch` layer. It validates CSRF, enforces roles, filters and
paginates traces/threads, mutates projects/keys/feedback and returns real-shaped
payloads from `src/test/fixtures.ts`. `src/test/setup.ts` provides jsdom shims
(matchMedia, ResizeObserver, clipboard, pointer capture, blob URLs).

Covered: auth/login, invalid credentials, validation, 401 expiry, logout with
CSRF, bootstrap; dashboard metrics, range switch, nullable empty state, error +
retry; trace explorer search debounce, filters, pagination, reset, URL sync,
empty/error; run-tree builder (orphans, cycles, ordering, timing) unit tests;
trace detail selection, inspector tabs, error/usage views, feedback validation +
submit; thread list + detail timeline/aggregates/feedback; project
create/edit/archive/reactivate + member read-only; API key create one-time
reveal/copy/dismiss/rotate/revoke + role gate; settings profile, password,
organization rename/members, theme persistence, platform info, export download,
typed-slug delete, member gate; CSRF helper, error envelope, 404 route and error
boundary.

## Production build & Docker

```bash
npm run build                              # → dist/
docker build -t opensmith-web:0.1.0 frontend/
```

`Dockerfile`:

1. `FROM node:22-alpine AS build` → `npm ci` → `npm run build`.
2. `FROM nginx:1.27-alpine AS runtime` → static bundle + `nginx.conf` +
   `nginx-security-headers.conf` (copied to `/etc/nginx/snippets/opensmith-security-headers.conf`).

The runtime image serves the SPA on port 80 and proxies `/api/` to
`http://api:8000`. It contains no Node.js, source, toolchain or secrets.

### nginx behaviour

- SPA fallback `try_files $uri $uri/ /index.html`; `/assets/*` cached
  `public, max-age=31536000, immutable`; `index.html` is `no-store`.
- `/api/` → `http://api:8000` preserving URI, `Host`, `X-Real-IP`,
  `X-Forwarded-For/Proto/Host/Port`, `X-Request-ID` and cookies.
- `client_max_body_size 5m`; proxy connect 10s, send/read 300s; request
  buffering on, response buffering off (NDJSON export streams).
- OTLP/gzip pass-through: `Content-Type` and `Content-Encoding` forwarded
  verbatim; nginx never decompresses request bodies; gzip off for `/api/` so
  streamed exports and encoded API responses are unchanged.
- gzip on for static text/JS/CSS/SVG/JSON.
- Security headers: CSP (`default-src 'self'; script-src 'self'; style-src 'self'
  'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:;
  connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self';
  frame-ancestors 'none'`), `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`,
  `X-Frame-Options: DENY`, COOP/CORP.
- `/healthz` for the container healthcheck (does not touch the API).
- No TLS in this container — terminate TLS in front in production; the session
  cookie `Secure` flag is backend/config concern.

CSP rationale: no inline scripts (`theme-init.js` is external); fonts are
self-hosted; `style-src 'unsafe-inline'` is needed by React/Radix/Recharts inline
style attributes. CORS is unnecessary: the browser only calls same-origin `/api`.

## Directory map

```
frontend/
├── Dockerfile                    node:22-alpine build → nginx:1.27-alpine runtime
├── nginx.conf                    SPA, /api proxy, gzip, cache, security headers
├── nginx-security-headers.conf   shared header snippet (included by nginx.conf)
├── package.json / package-lock.json
├── vite.config.ts                dev proxy (VITE_API_PROXY_TARGET), chunks, Vitest
├── tailwind.config.ts            token palette, fonts, animations
├── public/                       favicon.svg (original mark), theme-init.js
└── src/
    ├── main.tsx / App.tsx        providers, auth/bootstrap routes, 404
    ├── index.css                 dark/light CSS tokens + component utilities
    ├── lib/                      api, types, normalizers, format, trace-tree,
    │                             trace-filters, feedback, permissions, links
    ├── context/                  auth, projects, theme
    ├── hooks/                    useApiQuery (abort/race-safe), debounce, title
    ├── layout/AppLayout.tsx      sidebar, switcher, environment, user menu
    ├── components/               brand, ui, traces
    ├── pages/                    auth + Dashboard/Traces/TraceDetail/Threads/
    │                             ThreadDetail/Projects/ApiKeys/Settings/NotFound
    └── test/                     setup, fixtures, fake API, render helper, tests
```

## API contract notes

- Shapes follow `docs/API.md` + canonical envelopes agreed with backend:
  `/auth/me` → `{user, memberships}`; `/projects` → `{items}`; key create/rotate
  → `{api_key, key, revoked_key_id?}`; feedback create → `{feedback, deduplicated}`;
  members → `{items}`; export NDJSON; deletion counts; etc.
- `src/lib/normalize.ts` tolerates harmless envelope variants (`trace_id`/`id`,
  `{project}` vs bare project) and fills nullable defaults; it never invents rows
  or metrics.
- Trace/thread detail always send explicit `project_id`. Not-visible IDs produce
  a focused "not found in this project" state with recovery links.
- OTLP endpoint/protocol/limits and platform version come from `GET /meta` (with
  documented v0.1.0 fallbacks); the OTLP exporter snippet uses the current origin.
- Errors are parsed from `{error:{code,message,fields?}}`; field errors map to
  form inputs, and `401/403/404/409/422/429/5xx`/network errors get distinct,
  user-safe messaging.
