<div align="center">

<img src="https://img.shields.io/badge/Groven-Client%20Management-0F6E56?style=for-the-badge&logo=leaf&logoColor=white" alt="Groven" />

# 🌿 Groven
### Multi-Tenant Client Management SaaS

*One workspace per client. Every request tracked. Zero chaos.*

[![Django](https://img.shields.io/badge/Django-5.x-092E20?style=flat-square&logo=django&logoColor=white)](https://djangoproject.com)
[![React](https://img.shields.io/badge/React-18-61DAFB?style=flat-square&logo=react&logoColor=black)](https://react.dev)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?style=flat-square&logo=postgresql&logoColor=white)](https://postgresql.org)
[![Redis](https://img.shields.io/badge/Redis-7-DC382D?style=flat-square&logo=redis&logoColor=white)](https://redis.io)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?style=flat-square&logo=docker&logoColor=white)](https://docker.com)
[![Stripe](https://img.shields.io/badge/Stripe-Billing-635BFF?style=flat-square&logo=stripe&logoColor=white)](https://stripe.com)

</div>

---

## What is Groven?

Groven gives freelancers and agencies a branded subdomain workspace (`agency.groven.in`). Clients get an isolated portal to submit requests, track progress, and communicate — without ever seeing another client's data.

```
Provider Dashboard          Client Portal
─────────────────           ──────────────
All clients in one view     Submit requests
Manage request pipeline     Track status live
Chat with each client       Chat with provider
Live notification feed      Get notified instantly
Analytics & insights        Multi-portal switcher
```

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| **Backend** | Python 3.11, Django 5, Django REST Framework |
| **Realtime** | Django Channels, Daphne (ASGI), WebSockets |
| **Frontend** | React 19, Vite, Redux Toolkit |
| **Database** | PostgreSQL 16 |
| **Cache/Queue** | Redis 7, Celery, Celery Beat |
| **Payments** | Stripe (subscriptions + webhooks) |
| **Auth** | JWT (SimpleJWT), email and password |
| **Infra** | Instabox, Docker, Nginx, Cloudflare Workers Static Assets |
| **Email / files** | Resend, Supabase Storage (private files and public branding) |
| **CI/CD** | GitHub Actions |
| **AI** | OpenAI — summaries, categorisation, reply suggestions |

---

## Architecture

The production configuration separates frontend hosting from the application services. Dynamic tenant addresses remain subdomains of the configured apex domain.

```mermaid
flowchart TD
    Browser[Browser] --> Assets[Cloudflare static assets]
    Browser --> Tunnel[Cloudflare Tunnel]
    Tunnel --> Gateway[Nginx on Instabox]
    Gateway --> HTTP[Django and Gunicorn]
    Gateway --> WS[Daphne and Channels]
    HTTP --> DB[PostgreSQL]
    HTTP --> Redis[Redis]
    WS --> Redis
    Redis --> Jobs[Celery worker and Beat]
    Jobs --> Mail[Resend]
    HTTP --> Storage[Supabase Storage]
```

The browser uploads directly using a temporary, authorized storage URL. The backend validates the stored object before registering it. All production domains, origins, buckets and credentials are configuration values.

---

## Key Features

- 🏢 **Multi-tenancy** — full data isolation per tenant via `tenant_id` scoping
- 🌐 **Global Identity** — one account works across all provider portals
- ⚡ **Real-time** — WebSocket-powered live feed, zero polling
- 📧 **Invite system** — branded invite emails, 48hr token expiry
- 🤖 **AI layer** — auto-summary, categorisation, reply suggestions via OpenAI
- 💳 **Billing** — Stripe subscriptions, Free vs Pro plan enforcement
- 🔐 **Secure** — JWT auth, subdomain middleware, tenant membership checks on every request

---

## Local Development

```bash
# Clone and setup
git clone https://github.com/shaad4/groven-platform.git
cd groven-platform
cp .env.example .env
cp frontend/.env.example frontend/.env
# Fill in credentials in both files before starting services.

# Start all services
docker compose up -d

# Run migrations
docker compose exec backend python manage.py migrate

# Frontend
cd frontend && npm install && npm run dev
```

> Groven uses `lvh.me` for local subdomain routing — `tenant.lvh.me:5173` resolves to `127.0.0.1` with no hosts file changes needed.

---

## Environment Variables

Use [`.env.example`](.env.example) for Django, PostgreSQL, Redis, Resend, Supabase Storage, optional legacy S3, AI providers, Stripe, and the platform administrator. Copy it to the repository-root `.env`, which Docker Compose loads into the backend services. Populate the blank credentials and replace the example database password.

Use [`frontend/.env.example`](frontend/.env.example) for Vite. Its values are public and embedded at build time; never put API secrets in a `VITE_*` variable.

The local frontend expects HTTPS at `lvh.me:5173` and a separately available HTTPS/WebSocket backend at `api.lvh.me:8443`. The existing Vite proxy forwards `/api` there. The root example uses Docker service names (`postgres`, `redis`); change these hosts when running the backend outside Docker. The supplied Compose Nginx configuration targets `groven.in` with deployment TLS certificates, so it is not a local HTTPS setup by itself.

Production uses `config.production` and the separate application/deployment examples in [the deployment runbook](docs/deployment.md). Vite production builds require an explicit `VITE_APP_DOMAIN` and absolute HTTPS `VITE_API_BASE_URL`; the development `/api` proxy is not included in a build. `VITE_PORT` controls the local Vite server port and generated links unless `VITE_APP_ORIGIN` is supplied. Real environment files remain ignored by Git.

### Call relay configuration

Calls across restrictive networks need a reachable TURN service; this repository does not provision one. Configure `TURN_URLS` and `TURN_SHARED_SECRET` in the backend environment. With coturn, enable `use-auth-secret` and set `static-auth-secret` to the same secret, following the [coturn configuration reference](https://github.com/coturn/coturn/blob/master/examples/etc/turnserver.conf). Configure its public address, realm, TLS certificate, listening ports, and relay firewall range for your deployment. Offer UDP and TLS/TCP relay URLs where available.

The authenticated `GET /api/requests/{id}/call-config/` endpoint checks access to the request and returns `data.ice_servers`, `data.turn_available`, and `data.expires_at`. TURN usernames contain an expiry and user ID; credentials are signed server-side and expire after `TURN_CREDENTIAL_TTL` seconds (default 3600; allowed 300–86400). Fetch configuration when starting or accepting each call. Responses cannot be cached. Never put the shared secret in frontend code or a `VITE_*` variable.

When both TURN settings are empty, the endpoint returns `STUN_URLS` only (default Google STUN). Direct connections can work, but relay-dependent networks will not. Partial or invalid relay configuration returns HTTP 503. Test a deployed relay between separate networks; a local browser test cannot establish relay availability.

---

## Deployment

Use the [Instabox and Cloudflare deployment runbook](docs/deployment.md). It covers configuration, the current VM inventory, storage migration checks, immutable image releases, backups, canary routes, compatibility assets and rollback.

- **Frontend:** Cloudflare Workers Static Assets with apex/wildcard Worker Routes. The API and tenant-specific manifest requests retain explicit origin bypasses.
- **Backend:** one immutable image for Django, Daphne, the Celery worker and Beat. Existing PostgreSQL/Redis images and data volumes are verified and reused.
- **Email:** all transactional paths use Django's configured Resend backend, with bounded retries and provider acceptance tracking.
- **Files:** Supabase private attachments and public branding; existing object keys/provider access are retained until their migration is verified.
- **CI:** pull requests into `develop` run backend tests, real PostgreSQL migrations, frontend tests/build/lint, deployment tooling tests and an application-image smoke check.
- **CD:** the **Release selected revision** workflow builds a reviewed commit and only promotes backend/frontend when explicitly selected. Merging this PR does not deploy.

The root `docker-compose.yml` and `frontend/nginx.conf` describe the previous single-host TLS setup. They are not the new production deployment entry point. Do not reset the live checkout or replace its volumes with those from the legacy file.

No provider keys, machine identifiers, production paths or bucket names belong in source code. Keep app secrets in the private VM environment and transport credentials in the selected GitHub environment.

---

## Plans

| | Free | Pro |
|--|------|-----|
| Clients | 3 | Unlimited |
| Active Requests | 10 | Unlimited |
| Real-time feed | ✅ | ✅ |
| AI features | ❌ | ✅ |
| White-labeling | Basic | Full |

---

<div align="center">

Built with 🌿 by the Groven team · [groven.in](https://groven.in)

</div>

### PWA device notifications

Web Push delivers workspace updates and incoming-call alerts on Android and installed iOS/iPadOS 16.4+ Home Screen apps. Users enable **Device notifications** inside the notification panel on each device. OS Focus settings and notification permissions still apply. Incoming calls use system notifications; opening one joins the request page, where the user accepts camera/microphone capture. A PWA does not provide an iOS CallKit phone screen or a custom background ringtone.

Deployment setup:

1. Install backend requirements and run `python manage.py migrate`.
2. Run `python manage.py generate_push_keys` once. Store the generated `WEB_PUSH_PUBLIC_KEY` and `WEB_PUSH_PRIVATE_KEY` securely in the backend environment; do not commit them. Set `WEB_PUSH_SUBJECT` to a monitored `mailto:` address. Keep the same pair across backend and Celery workers and subsequent deployments.
3. Restart backend and Celery workers. Redis is required for short-lived incoming-call replay. Permit outbound HTTPS to FCM, Mozilla Push, and `*.push.apple.com`.
4. Open the installed app, enable device notifications, then verify an update and a call with the app backgrounded on a real Android and iPhone. Ringing invitations expire after 60 seconds; ending a call removes the pending signaling. SDP and ICE are never included in notification payloads.

Call connectivity still requires the TURN configuration described above for restrictive networks. Camera retry keeps microphone audio connected and uses default device camera settings. Test hardware capture on the affected device; a granted browser permission cannot guarantee that an OS or another application has released the camera.

## License

This project is licensed under the GNU Affero General
Public License v3.0 (AGPL-3.0).

See the [LICENSE](LICENSE) file for details.

Copyright © 2026 Mohammed Shaad N
