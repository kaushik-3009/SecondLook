# Deploying Second Look

## The quick way: one command on Fly.io

```bash
./deploy/fly-deploy.sh my-second-look      # needs flyctl, logged in, and an OpenRouter key
```

The script creates the Fly app, a Fly Postgres database (or uses `DATABASE_URL` if you set one), the worker's
volume and the secrets (`OPENROUTER_API_KEY`, `DASHBOARD_TOKEN`, `SESSION_SECRET`, `PUBLIC_URL`), deploys, and
scales to one web machine and one worker. It ends by printing `https://<app>.fly.dev/setup?token=<DASHBOARD_TOKEN>`.

Open that link and click **Create GitHub App**. Second Look sends GitHub an app manifest (name, permissions,
events, webhook URL pointing at your deployment); you confirm on GitHub, and GitHub returns the new App's ID,
private key, webhook secret and OAuth client to `/setup/callback`, which stores them in the `app_credentials`
table. Web and worker load them at start (and on demand, so nothing needs a restart). Environment variables, if
set, always take precedence. `/setup` requires the dashboard token, so nobody else can claim a fresh deployment.
Then click **Install on repositories**.

Elsewhere, `docker compose up -d` with `OPENROUTER_API_KEY`, `DASHBOARD_TOKEN` and `PUBLIC_URL` in `.env` and the
same `/setup` link. The rest of this guide is the manual route, step by step.

## 1. Create the GitHub App (manual alternative to /setup)

Settings → Developer settings → GitHub Apps → *New GitHub App* (or use the manifest in
`deploy/github-app-manifest.json`):

- **Webhook URL**: `https://<your-app>.fly.dev/webhooks/github`
- **Webhook secret**: a random string (`openssl rand -hex 32`); it becomes `GITHUB_WEBHOOK_SECRET`
- **Repository permissions**: Contents *read & write* (write is only used for `@second-look add test`),
  Metadata *read*, Pull requests *read & write*, Checks *read & write*, Issues *read*
- **Subscribe to events**: Pull request, Issue comment, Pull request review comment
- Generate a **private key** (`.pem`) and note the **App ID** and the app **slug**.

### Sign in with GitHub (optional, for a shared or hosted dashboard)

On the App's settings page, set **Callback URL** to `https://<your-app>.fly.dev/oauth/callback`, then
`fly secrets set GITHUB_CLIENT_ID=… GITHUB_CLIENT_SECRET=… SESSION_SECRET=$(openssl rand -hex 32) PUBLIC_URL=https://<your-app>.fly.dev`.
Anyone can then sign in with GitHub and sees only the installations they have access to; people without one are
walked through installing the app. `DASHBOARD_TOKEN` still works as an operator view of everything.

## 2. Database

Any Postgres ≥ 13. On Fly: `fly postgres create` then `fly postgres attach`, or use Neon/Supabase and set
`DATABASE_URL`. Migrations run automatically when `web` boots (`secondlook migrate` runs them by hand).

## 3. Deploy to Fly.io

```bash
fly launch --no-deploy --copy-config --name <your-app>
fly volumes create secondlook_data --size 30 --region iad      # worker: mirrors, env cache, docker images
fly secrets set \
  DATABASE_URL='postgres://…' \
  GITHUB_APP_ID=123456 GITHUB_APP_SLUG=second-look \
  GITHUB_PRIVATE_KEY="$(cat second-look.private-key.pem)" \
  GITHUB_WEBHOOK_SECRET=… \
  OPENROUTER_API_KEY=… \
  DASHBOARD_TOKEN=$(openssl rand -hex 16)
fly deploy
fly scale count web=1 worker=1
```

The model defaults to GLM-5.3-Flash through OpenRouter (`SECONDLOOK_MODEL` and `OPENROUTER_PROVIDERS` in
`fly.toml`). To use Claude, set `SECONDLOOK_MODEL=claude-opus-5-5` and the secret `ANTHROPIC_API_KEY` instead.

`fly.toml` defines two process groups. `web` is small. `worker` is a `performance-2x` / 8 GB machine
with a volume; its entrypoint starts an inner `dockerd`, so verification tests run in throw-away
containers with no network. Check with `fly logs -i <worker machine>` for `worker started`.

Other hosts: anything that runs a container plus Docker for the worker works (a VM with Docker,
`docker compose`). On platforms without nested containers (Cloud Run, Render), run the worker with
`SANDBOX_BACKEND=unshare` and the language toolchains installed in the image. That gives weaker filesystem
isolation (see ARCHITECTURE.md), or you can run the worker on a separate VM.

## 4. Install and smoke-test

1. Install the app on a repository (App settings → Install App).
2. Optionally add `.secondlook.yml` (see `docs/CONFIG.md`).
3. Open a PR. Within seconds the dashboard (`https://<your-app>.fly.dev/?token=<DASHBOARD_TOKEN>`) shows
   a `queued` → `running` review; the PR gets a "Second Look" check run, and comments only if something
   survives verification.
4. GitHub → App settings → Advanced shows every delivery; "Redeliver" should produce a `duplicate`
   outcome (idempotency check).

### Acceptance demo (public repo)

`docs/demo/` contains a tiny Python project and a PR patch with an off-by-one bug:

```bash
gh repo create <you>/second-look-demo --public --clone && cd second-look-demo
cp -r ../SecondLook/docs/demo/project/. . && git add -A && git commit -m init && git push -u origin main
git checkout -b tweak && git apply ../SecondLook/docs/demo/bug.patch && git commit -am "Avoid negative slicing" && git push -u origin tweak
gh pr create --fill
```

Expected: one inline comment on `mylib/seq.py`, tier **confirmed** (the generated test fails on the PR
and passes on `main`), with a `suggestion` block containing the fix.

## 5. Local development

```bash
docker compose up --build          # Postgres + web + worker (worker uses the host's Docker)
npx smee-client -u https://smee.io/<channel> -t http://localhost:8080/webhooks/github
```
