<div align="center">

# 🌿 Groven

**A branded client portal for freelancers, agencies, and service teams.**

Manage client onboarding, requests, and delivery reviews in one workspace.

[Live app](https://groven.in) · [Watch the demo](#product-demo) · [Run locally](#run-locally) · [Contributing](CONTRIBUTING.md) · [AGPL-3.0](LICENSE)

</div>

## Product demo

Watch fictional agency Northlight Studio brand its client portal, receive a design brief, clarify it in live chat, and send work for approval. The short inline preview is silent; the full recording includes English narration and captions.

[![Animated preview: branded portal, live discussion, and delivery approval](docs/demo/groven-preview.gif)](https://drive.google.com/file/d/1-y3X_48Pj-Hx1EjaKJSvWbTa3oQzNkuA/view?usp=drivesdk)

[Watch the narrated walkthrough on Google Drive](https://drive.google.com/file/d/1-y3X_48Pj-Hx1EjaKJSvWbTa3oQzNkuA/view?usp=drivesdk) · [Download MP4](docs/demo/groven-walkthrough.mp4) · [Read the demo steps and see the sample logo](docs/demo/README.md)

| Provider workspace | Client portal |
| --- | --- |
| ![Provider workspace with request metrics and recent work](docs/demo/provider-dashboard.webp) | ![Client portal showing a request and its delivery review](docs/demo/client-request.webp) |

At [groven.in](https://groven.in) you can see the public site and sign up for your own workspace.

## Key features

- **Onboarding and identity:** Invite clients into a branded workspace. One account can have client memberships in multiple workspaces.
- **Request workflow:** Clients submit briefs and track requests; providers triage work and send deliveries. Clients approve a delivery to close a request or ask for changes.
- **Collaboration:** Request-level chat, file attachments, WebSocket updates, and browser-based calls.
- **Notifications:** In-app activity, background email, and optional Web Push on supported devices.
- **Billing and AI:** Stripe subscriptions with workspace usage limits; optional AI summaries, categorization, and reply suggestions backed by Gemini and Groq.

## Architecture

Groven is a **Django modular monolith**. HTTP, WebSocket, Celery worker, and scheduler processes use the same backend code and application image. A global user account is linked to each workspace through a tenant membership. The backend checks membership and role before granting access to workspace data.

```mermaid
flowchart LR
  Browser[React browser app] --> Assets[Cloudflare Workers Static Assets]
  Browser --> Gateway[Nginx over Cloudflare Tunnel]
  Gateway --> API[Django REST / Gunicorn]
  Gateway --> WS[Django Channels / Daphne]
  API --> DB[(PostgreSQL)]
  WS --> DB
  API --> Redis[(Redis)]
  WS --> Redis
  Beat[Celery Beat] --> Redis
  Redis --> Worker[Celery worker]
  Worker --> DB
  Worker --> Mail[Resend]
  Stripe[Stripe webhooks] --> Gateway
  API --> Storage[Supabase Storage]
  Browser -->|Signed object URLs| Storage
```

**Stack:** Python 3.12, Django 6, Django REST Framework, PostgreSQL 16, Redis 7, Celery, React 19, Vite, and Redux Toolkit. See the [deployment runbook](docs/deployment.md) for production operations and [integration notes](docs/integrations.md) for environment variables, calls, and Web Push.

## Run locally

You need Git, Docker with Compose v2, and Node.js 24. Use fresh local volumes and never copy production credentials.

```bash
git clone https://github.com/shaad4/groven-platform.git
cd groven-platform
cp .env.example .env
cp frontend/.env.example frontend/.env
openssl rand -hex 32
```

In the root `.env`, set `SECRET_KEY` to the generated value and choose a local `DB_PASSWORD`. Keep the console email backend. Until the AI clients are initialized on demand, set `GEMINI_API_KEY=local-placeholder` and `GROQ_API_KEY=local-placeholder` for a local run without AI. These are not working API keys; don't use AI features with them.

In `frontend/.env`, point the Vite dev proxy to Daphne and clear the explicit WebSocket URL so the browser uses Vite for both HTTP and WebSocket traffic:

```dotenv
VITE_DEV_API_PROXY_TARGET=http://127.0.0.1:8001
VITE_WS_BASE_URL=
```

From the repository root, start only the local services. The [override](deploy/development/compose.yml) exposes Daphne on loopback; it does not start legacy Nginx or use its production TLS files.

```bash
groven_compose() {
  docker compose -p groven-local -f docker-compose.yml -f deploy/development/compose.yml "$@"
}
groven_compose up -d postgres redis
# Wait until PostgreSQL accepts connections before running migrations.
groven_compose exec postgres sh -c 'pg_isready -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
groven_compose run --rm daphne python manage.py migrate --noinput
groven_compose run --rm daphne python manage.py shell -c 'from apps.tenants.models import Plan; Plan.objects.get_or_create(name="free", defaults={"client_limit": 3, "request_limit": 10, "price_monthly": 0})'
groven_compose up -d daphne celery_worker
groven_compose logs -f celery_worker
```

In a second terminal, from the repository root:

```bash
cd frontend
npm ci
npm run dev -- --host 127.0.0.1
```

Open [https://lvh.me:5173](https://lvh.me:5173) and accept the local Vite certificate. The apex and workspace subdomains resolve to loopback. If prompted on the workspace subdomain, accept the development certificate there too.

1. Create a provider account. Open the verification link printed in the local Celery worker logs, then set up your workspace.
2. Invite a fictional client. Open the invitation from the worker logs in a separate browser profile.
3. Submit a text request, deliver a link, and approve the delivery. Use fictional data; the local mail logs contain verification and invite tokens.

Live email delivery, object uploads, Stripe, Web Push, and TURN relay each require separate development configuration. To stop the stack without deleting your database, run `groven_compose down` from the first terminal.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the PR workflow and verification commands.

## License

Groven is licensed under the [GNU Affero General Public License v3.0](LICENSE). Copyright © 2026 Mohammed Shaad N.
