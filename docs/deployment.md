# Instabox backend and Cloudflare static frontend

This deployment keeps Django, Daphne, Celery, PostgreSQL, Redis and Nginx on the existing VM. Cloudflare Workers Static Assets serves the compiled frontend through apex and wildcard **Worker Routes**, so workspace subdomains do not require individual domain registration. There is no JavaScript application server or business logic in a Worker.

The release workflow is **manual only**. A merge does not deploy. A dispatch resolves a selected branch/tag once to a full Git SHA, runs the reusable checks, and builds an immutable GHCR image. Backend and frontend promotion are independent opt-in inputs, both false by default. When both are selected, the backend must succeed before frontend traffic changes.

## Before the first release

The previously reported live installation has untracked deployment files and image overlays, so it cannot be replaced safely from the GitHub checkout alone. Inventory and preserve its worktree, mounted settings, environment secrets, email changes, storage configuration, current images, database and Redis volume names, and Cloudflare routing. Reconcile the required implementation into the release branch first. Do not reset or clean the live checkout.

Preserve `SECRET_KEY`, cookie scope, VAPID keys, existing data and object keys. In particular, copying the blank `COOKIE_DOMAIN` example would switch to host-only cookies; that can leave duplicate same-name parent-domain and host cookies. Carry the current scope through the first rollout and test session refresh/logout before any deliberate cookie migration.

Create a database dump, retain an off-VM copy, and rehearse restoration into a separate PostgreSQL instance. The deployment automatically makes a custom-format dump and validates its archive listing before changing application services. That archive check is **not** a restore rehearsal. Docker volumes remain on the VM and are not independent backups.

Prepare staging with separate PostgreSQL, Redis, volumes, storage buckets and integration credentials. Use an anonymized database copy and test recipients. Set `ENABLE_BEAT=false` until scheduled external effects are isolated. Never point staging workers or Beat at production Redis. Never run two PostgreSQL servers against one volume.

## Configuration ownership

### Private application environment on the VM

Start from [`application.env.example`](../deploy/production/application.env.example). Store the real file outside the checkout, owned by the deployment user with mode `0600`. It contains Django, database, email, object-storage and enabled integration credentials. These values are **not GitHub Actions secrets** and are not sent through the deployment transport.

The production Compose file supplies `APP_DOMAIN`, `API_HOSTNAME`, `FRONTEND_URL`, the internal database/Redis addresses, static root and `config.production`. PostgreSQL receives only its three `POSTGRES_*` values; it does not receive email or storage credentials.

Required operational setup includes:

- A strong existing Django secret, database credentials, and correct cookie scope.
- A verified Resend sender and API key. Test transactional links and delivery using the intended sender.
- The Supabase Storage S3 endpoint, region and generated S3 access credentials. Keep these server-side; they are different from browser-facing anonymous keys.
- Separate private attachment and public branding buckets, with the intended bucket policies, public base URL and allowed browser origins/methods.
- A **bucket-level upload size limit no greater than `STORAGE_MAX_FILE_SIZE_BYTES`**. Presigned PUT cannot enforce the maximum before object bytes are written. Confirmation still validates object metadata.
- Capacity and cleanup policy for temporary pending objects and the extra copy created during confirmation. Use the [manual staging-object cleanup procedure](storage-cleanup.md) to preview expired uploads before explicitly deleting eligible staging copies. Nothing is scheduled automatically; do not assume pending uploads disappear on their own.
- Explicit legacy provider/bucket mapping and retained credentials for existing files. `check_storage_migration` blocks ambiguous or inaccessible legacy configurations instead of guessing where data lives.

New frontend uploads declare `upload_protocol=method`. Old clients can retain the POST protocol when an explicit legacy AWS S3 location remains configured. With Supabase alone and no compatible legacy S3 location, old clients receive a reload-required response before an upload is signed. Preserve legacy access through the browser update window if uninterrupted uploads from old tabs are required.

### Non-secret deployment environment on the VM

Start from [`deployment.env.example`](../deploy/production/deployment.env.example). Values are literal: shell commands and `$VARIABLE` interpolation are rejected. Quote paths containing spaces. The private application environment separately follows Docker Compose dotenv syntax, including its rules for literal dollar signs in secrets.

| Variable | Meaning |
|---|---|
| `DEPLOY_ROOT` | Dedicated persistent directory for immutable releases, state, lock and backups; choose a new directory outside the live checkout. |
| `APP_ENV_FILE` | Absolute path to the private application environment. |
| `COMPOSE_PROJECT_NAME` | The existing verified project name. |
| `APP_DOMAIN`, `API_HOSTNAME`, `FRONTEND_URL` | Apex domain, direct API subdomain, and HTTPS apex frontend origin. |
| `API_LISTEN_PORT` | Existing local origin port used by the host-level tunnel. |
| `POSTGRES_IMAGE`, `REDIS_IMAGE` | Immutable references identifying the images already running; upgrades are separate changes. |
| `NGINX_IMAGE` | Reviewed immutable Nginx image, compatible with the supplied gateway configuration. |
| `POSTGRES_VOLUME_NAME`, `REDIS_VOLUME_NAME`, `STATIC_VOLUME_NAME`, `BEAT_VOLUME_NAME` | Exact existing external volume names. Provision the new Beat state volume deliberately before the first release. |
| `WEB_CONCURRENCY`, `CELERY_CONCURRENCY` | Worker counts selected for measured VM resources; default 2 each. |
| `ENABLE_BEAT` | `true` for one production scheduler; keep `false` on restored staging until its external effects are isolated. |
| `ORIGIN_FRONTEND_MODE` | `legacy` during backend-first migration; explicitly change to `api-only` after verified edge cutover. |
| `LEGACY_FRONTEND_DIR` | Required absolute directory containing preserved frontend files in legacy mode; remove it for api-only mode. |

The application runtime uses UID/GID 10001. Release setup initializes ownership of the static and Beat directories. Keep the existing PostgreSQL 16 cluster and image. Preflight verifies that the configured database/Redis volumes and image IDs match the running infrastructure; it does not create an empty database or recreate those services.

The gateway binds only `127.0.0.1:API_LISTEN_PORT`, so the existing host-level `cloudflared` service must target that listener. Configure and verify the tunnel service separately. Preserve original Host and HTTPS forwarding; the application trusts the verified proxy chain. API and database container ports are not published.

### GitHub configuration

Set repository variable `PYTHON_BASE_IMAGE` to a reviewed registry reference with a SHA-256 digest for the supported Python runtime. Configure environments named `staging` and `production`, with appropriate reviewers/access rules. The code cannot create or verify GitHub environment protection settings.

| GitHub environment value | Use |
|---|---|
| Secret `INSTABOX_API_KEY` | Official CLI transport to the intended machine; scope it to the required commands/files. |
| Variables `INSTABOX_MACHINE`, `DEPLOY_ROOT`, `DEPLOY_CONFIG_FILE` | Machine identity and absolute VM paths. |
| Variables `APP_DOMAIN`, `API_HOSTNAME`, `FRONTEND_URL` | Public values matching the VM configuration. |
| Secret `CLOUDFLARE_API_TOKEN` | Static Worker deployment and zone route management; restrict it to the intended account/zone with Workers Scripts edit and Workers Routes edit plus necessary read access. |
| Variables `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_ZONE_ID`, `CLOUDFLARE_WORKER_NAME` | Frontend account, zone and Worker identity. |
| Variable `CLOUDFLARE_COMPATIBILITY_DATE` | Reviewed pinned compatibility date. |
| Variable `CANARY_HOSTNAME` | One existing tenant hostname for initial canary rollout. |
| Variable `LEGACY_ORIGIN_PREFIXES` | Optional comma-separated legacy paths such as `/api/,/ws/,/static/`. |
| Variable `TENANT_RESERVED_SUBDOMAINS` | Optional custom reserved names matching the VM application setting; passed to the frontend build. |
| Variable `VITE_WS_BASE_URL` | Optional WebSocket origin override; otherwise derived from the configured API URL. |
| Variable `LEGACY_FRONTEND_DIR` | Prepared origin artifact directory for the first edge deployment, when no prior workflow artifact exists. |

The workflow’s own `GITHUB_TOKEN` pushes the image to GHCR. If that package is private, configure read-only registry credentials on the VM under the deployment user before releasing. Application credentials are not used for registry or cloud deployment access.

Instabox and Wrangler are exact dependencies in [`deploy/tools/package-lock.json`](../deploy/tools/package-lock.json). Install with `npm ci --ignore-scripts` in that directory. The official CLI reference and installed CLI help verified `exec`, binary `--stdin`, background jobs, `jobs wait`, and `pull`. No downloaded shell installer or guessed SDK operation is used. [Instabox CLI reference](https://instabox.sh/docs/reference/cli.md)

## Routing and frontend ownership

Keep verified proxied apex/wildcard DNS records pointing to the existing Cloudflare Tunnel origin. The frontend Worker intercepts routes; it does not replace those records with Workers Custom Domains. Pages and Workers Custom Domains do not provide the required wildcard custom-domain arrangement. [Pages known issues](https://developers.cloudflare.com/pages/platform/known-issues/) · [Worker Routes](https://developers.cloudflare.com/workers/configuration/routing/routes/)

The route helper builds these patterns from configuration:

| Pattern | Ownership |
|---|---|
| Apex `/*` and wildcard-subdomain `/*` | Static frontend Worker. |
| API-host `/*` | No-script exclusion; request continues through the tunnel. |
| Apex/wildcard `/manifest.json*` | No-script exclusion preserving tenant Host and query strings. |
| Canary-host `/manifest.json*` and configured backend paths | Exact-host no-script exclusions for canary precedence. |
| Configured legacy `/api/*`, `/ws/*` and other prefixes | No-script exclusions during the compatibility window. |

No-script routes are separate zone API resources: `script` is omitted from the payload. They are not placed in Wrangler’s positive `routes` array. The helper establishes and verifies exclusions **before** Wrangler deployment, then verifies them again afterward. It refuses to replace routes owned by another Worker. Exact-host catchalls can outrank wildcard-host path exclusions, so old canaries receive exact-host exclusions too. [Routes API](https://developers.cloudflare.com/api/workers/routes/methods/create/) · [Routing known issues](https://developers.cloudflare.com/workers/platform/known-issues/)

Use canonical `/api/` and `/ws/` URLs. Exact bare-prefix exclusions cover `/api` or `/ws` without a query; Cloudflare prohibits query parameters in route patterns. If a real legacy client uses a bare path plus query, review a broader reserved-prefix exclusion before cutover.

Once a Worker owns wildcard traffic, do not dispatch `canary` mode for that same Worker: reducing its route list could remove broad coverage. Use a separate canary Worker name/environment, or promote a reviewed release in wildcard mode. The route helper blocks this accidental downgrade.

`/grove-admin/*` remains React frontend navigation. Django `/admin/` and `/static/` are served by the API host; add legacy bypasses only when verified consumers require them. `/assets/*` is Vite output. The dynamic manifest stays on the origin, and Nginx preserves Host when forwarding it to Django.

## First frontend release without an existing frontend

For a genuinely fresh installation with no previous frontend assets, deploy and verify the backend first. Dispatch the release with `deploy_frontend=true`, `fresh_frontend_deployment=true`, and an empty `previous_frontend_run_id`. No origin asset capture or rollback artifact is produced. The route helper rejects this mode if the configured Worker already owns any routes in the zone. Existing route conflict checks and backend readiness checks still apply. The operator must independently confirm that no previous frontend needs preservation. Use wildcard mode for a fresh installation with no existing tenant canary; alternatively configure a valid canary hostname. The first release publishes `frontend-raw` and `frontend-current`; use its run ID for all subsequent frontend releases and leave the fresh option unchecked. There is no previous frontend rollback target for the first release.

## Release and recovery procedure

1. Reconcile live patches and verify recovery first. Configure exact volumes/images, registry access, the private application environment and the public deployment environment. Preserve an origin frontend artifact with its `index.html`, hashed assets and public files for migration fallback.
2. Run the checks and a staging release. The reusable workflow covers isolated backend tests, PostgreSQL migrations/integration tests, frontend lint/tests/build, and deployment-tool tests. Rehearse the same database migration against a restored representative database before production.
3. Dispatch **Release selected revision** with a reviewed branch, tag or SHA. Keep both promotion options false for an image-only validation/build. The selected ref is resolved once; downstream jobs use that exact SHA and its image digest.
4. Promote the backend first. The CLI sends only versioned deployment code and non-secret image metadata into a new immutable release directory. It does not overwrite the live checkout. A VM file lock serializes releases/backups. A background job avoids the CLI exec timeout; a timed-out CI wait does not kill that remote job. Check its reported job ID before retrying.
5. The release verifies infrastructure, pulls the image, makes/checks a database dump, runs deployment checks, applies migrations once, runs `check_storage_migration`, collects static files, replaces application services, starts at most one Beat, and probes Nginx through to Django’s database/cache readiness endpoint. It does not run `compose down`, delete volumes, or restore a database automatically. A failed release can leave some app services updated; inspect state before retrying.
6. Canary the frontend on one tenant. Supply the previous successful release run ID to download `frontend-raw`; the first edge release instead captures the prepared public origin artifact through the official CLI. The old backend may not have `/api/health/`, so this workflow requires the compatible backend release first; it is not a blind frontend-first migration. Keep the verified current storage provider and old-client protocol fallback through that compatibility release, then switch providers in a separate reviewed step if required. Verify login, refresh/logout, tenant membership rejection, WebSockets, invitation/reset links, manifests, uploads/downloads, branding and existing records in real browsers.
7. Expand to wildcard mode after the canary passes. Verify a new workspace address without individual domain setup. Keep compatibility routes and assets while old clients update; removing the origin frontend is a subsequent reviewed cleanup.

The asset packager retains the union of previous and new hashed files in the candidate. It also creates `frontend-rollback`, containing previous HTML/public files with both asset generations. `frontend-raw` stores the untouched new build and is the input for the next release; `frontend-current` records the deployed union. Using the raw build prevents recursively accumulating every historical asset generation. The normal window covers the current and immediately preceding releases; choose a longer bounded window deliberately if older browser sessions must remain supported. Archive artifacts are retained for 90 days in Actions; maintain longer-lived release artifacts elsewhere if recovery requirements exceed that retention.

For frontend rollback, deploy the prepared rollback artifact through the same validated routes. A native Worker version rollback can remove newer lazy-loaded chunks and does not provide this union guarantee. Disabling the Worker to return to the origin is appropriate only when that origin fallback has also been prepared with both asset generations and compatible configuration. The first origin capture requires a prepared public artifact directory with no symlinks, environment files or private keys; it preserves public files as well as the index and hashed assets.

For backend rollback, use the current release’s `release.py rollback` with the configured VM file, a previously successful full revision, and `--schema-compatible` after verifying compatibility with the current schema. The script skips migrations and never rewinds the database. If application settings changed, it additionally requires `--environment-reviewed`. Previous image digests and release records remain under `DEPLOY_ROOT`; keep their GHCR artifacts available.

Database restoration is a separate recovery operation and can discard writes after the dump. Use additive migrations during the split release so the previous application can still run. Readiness and test success establish specific checks, not zero downtime or full feature coverage. Instabox runtime/idle policies, storage capacity and availability remain properties of the configured machine/plan.

## Local verification without deployment

```bash
python -m unittest discover -s deploy/production/tests -v
python deploy/production/edge.py plan
python deploy/production/edge.py render --template frontend/wrangler.jsonc --output .deploy/wrangler.json
deploy/tools/node_modules/.bin/wrangler deploy --dry-run --config .deploy/wrangler.json
```

The edge commands require the public variables above; `plan` and `render` make no API changes. `transport.py --dry-run --revision FULL_SHA --image REGISTRY_IMAGE_DIGEST` validates public transport metadata and produces a deterministic bundle checksum without contacting the machine. Real `apply-bypasses`, Wrangler deployment, and transport commands are release actions and are not executed by PR checks.
