# Groven integration notes

## Environment variables

Use [`.env.example`](../.env.example) for Django, PostgreSQL, Redis, Resend, Supabase Storage, optional legacy S3, AI providers, Stripe, and the platform administrator. Copy it to the repository-root `.env`, which Docker Compose loads into the backend services. Populate the blank credentials and replace the example database password.

Use [`frontend/.env.example`](../frontend/.env.example) for Vite. Its values are public and embedded at build time; never put API secrets in a `VITE_*` variable.

For local development, follow the [loopback setup](../README.md#run-locally). For a native backend, change the example Docker hostnames to the addresses of your local services.

Production uses `config.production` and the separate application/deployment examples in [the deployment runbook](deployment.md). Vite production builds require an explicit `VITE_APP_DOMAIN` and absolute HTTPS `VITE_API_BASE_URL`; the development `/api` proxy is not included in a build. `VITE_PORT` controls the local Vite server port and generated links unless `VITE_APP_ORIGIN` is supplied. Real environment files remain ignored by Git.

## Call relay configuration

Calls across restrictive networks need a reachable TURN service; this repository does not provision one. Configure `TURN_URLS` and `TURN_SHARED_SECRET` in the backend environment. With coturn, enable `use-auth-secret` and set `static-auth-secret` to the same secret, following the [coturn configuration reference](https://github.com/coturn/coturn/blob/master/examples/etc/turnserver.conf). Configure its public address, realm, TLS certificate, listening ports, and relay firewall range for your deployment. Offer UDP and TLS/TCP relay URLs where available.

The authenticated `GET /api/requests/{id}/call-config/` endpoint checks access to the request and returns `data.ice_servers`, `data.turn_available`, and `data.expires_at`. TURN usernames contain an expiry and user ID; credentials are signed server-side and expire after `TURN_CREDENTIAL_TTL` seconds (default 3600; allowed 300–86400). Fetch configuration when starting or accepting each call. Responses cannot be cached. Never put the shared secret in frontend code or a `VITE_*` variable.

When both TURN settings are empty, the endpoint returns `STUN_URLS` only (default Google STUN). Direct connections can work, but relay-dependent networks will not. Partial or invalid relay configuration returns HTTP 503. Test a deployed relay between separate networks; a local browser test cannot establish relay availability.

## PWA device notifications

Web Push delivers workspace updates and incoming-call alerts on Android and installed iOS/iPadOS 16.4+ Home Screen apps. Users enable **Device notifications** inside the notification panel on each device. OS Focus settings and notification permissions still apply. Incoming calls use system notifications; opening one joins the request page, where the user accepts camera/microphone capture. A PWA does not provide an iOS CallKit phone screen or a custom background ringtone.

Deployment setup:

1. Install backend requirements and run `python manage.py migrate`.
2. Run `python manage.py generate_push_keys` once. Store the generated `WEB_PUSH_PUBLIC_KEY` and `WEB_PUSH_PRIVATE_KEY` securely in the backend environment; do not commit them. Set `WEB_PUSH_SUBJECT` to a monitored `mailto:` address. Keep the same pair across backend and Celery workers and subsequent deployments.
3. Restart backend and Celery workers. Redis is required for short-lived incoming-call replay. Permit outbound HTTPS to FCM, Mozilla Push, and `*.push.apple.com`.
4. Open the installed app, enable device notifications, then verify an update and a call with the app backgrounded on a real Android and iPhone. Ringing invitations expire after 60 seconds; ending a call removes the pending signaling. SDP and ICE are never included in notification payloads.

Call connectivity still requires the TURN configuration described above for restrictive networks. Camera retry keeps microphone audio connected and uses default device camera settings. Test hardware capture on the affected device; a granted browser permission cannot guarantee that an OS or another application has released the camera.
