# Contributing to Groven

Start with the [local setup](README.md#run-locally). Use fictional workspaces, clients, and requests when testing or recording.

## Propose a change

1. Check the [open issues](https://github.com/shaad4/groven-platform/issues) for existing work. For a larger change, describe the problem and proposed behavior before starting.
2. Fork the repository and branch from `develop`. Keep the change focused and add regression tests for behavior changes.
3. Open a pull request against `develop` with a summary, verification steps, and screenshots for UI changes. Include migration, configuration, or rollback notes when relevant.

Bug reports should include your environment, steps, and expected and actual results. Never include secrets, session tokens, verification links, or production data in issues or pull requests.

## Run checks

From the repository root, using Python 3.12 and Node.js 24:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r backend/requirements-test.txt
(
  cd backend
  pytest --ds=config.test_settings --no-cov -q
  python manage.py makemigrations --check --dry-run --settings=config.test_settings
)
(
  cd frontend
  npm ci
  npm run lint
  npm test -- --runInBand
  VITE_APP_DOMAIN=example.com VITE_APP_ORIGIN=https://example.com \
    VITE_API_BASE_URL=https://api.example.com/api VITE_WS_BASE_URL=wss://api.example.com \
    npm run build
)
```

The fast backend suite uses SQLite. [CI](.github/workflows/checks.yml) also runs the suite against PostgreSQL with migrations and checks the application image. For tenant-scoped changes, test both authorized access and denial from outside the tenant. Update the docs or relevant environment example when changing setup.

Make sure you have permission to share your contribution under the project's [AGPL-3.0 license](LICENSE).
