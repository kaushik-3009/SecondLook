#!/usr/bin/env bash
# Deploy Second Look to Fly.io in one command.
#
#   ./deploy/fly-deploy.sh my-second-look            # or: make deploy-fly APP=my-second-look
#
# Creates the Fly app, a Postgres database, the worker's volume and the secrets,
# deploys the web service and a worker, then prints a link that creates the
# GitHub App for you (no App ID or private key to copy by hand).
#
# Needs: flyctl (https://fly.io/docs/flyctl/install/), logged in with `fly auth login`,
# and an OpenRouter API key (asked for, or OPENROUTER_API_KEY in the environment).
# Optional environment:
#   REGION=iad              Fly region
#   FLY_ORG=personal        Fly organization
#   DATABASE_URL=...        use an existing Postgres instead of creating a Fly Postgres
#   SECONDLOOK_MODEL=...    a different model (default: z-ai/glm-5.3-flash)
set -euo pipefail

APP="${1:-${APP:-}}"
REGION="${REGION:-iad}"
FLY_ORG="${FLY_ORG:-personal}"
FLY="${FLY:-fly}"
cd "$(dirname "$0")/.."

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

command -v "$FLY" >/dev/null 2>&1 || die "flyctl is not installed: https://fly.io/docs/flyctl/install/"
"$FLY" auth whoami >/dev/null 2>&1 || die "not logged in to Fly.io: run 'fly auth login' first"
[ -n "$APP" ] || { read -r -p "Name for your Fly app (e.g. acme-second-look): " APP; }
[[ "$APP" =~ ^[a-z0-9][a-z0-9-]{1,61}$ ]] || die "app names use lowercase letters, digits and hyphens"
if [ -z "${OPENROUTER_API_KEY:-}" ]; then
  read -r -s -p "OpenRouter API key (sk-or-...): " OPENROUTER_API_KEY; echo
fi
[ -n "$OPENROUTER_API_KEY" ] || die "an OpenRouter API key is required (https://openrouter.ai/keys)"

say "1/6  Creating the app $APP"
if "$FLY" apps list 2>/dev/null | awk '{print $1}' | grep -qx "$APP"; then
  echo "app $APP already exists; reusing it"
else
  "$FLY" apps create "$APP" --org "$FLY_ORG"
fi

say "2/6  Database"
if [ -n "${DATABASE_URL:-}" ]; then
  echo "using the DATABASE_URL you provided"
  DB_SECRET=("DATABASE_URL=$DATABASE_URL")
else
  "$FLY" postgres create --name "$APP-db" --org "$FLY_ORG" --region "$REGION" \
    --initial-cluster-size 1 --vm-size shared-cpu-1x --volume-size 1
  "$FLY" postgres attach "$APP-db" --app "$APP"   # sets the DATABASE_URL secret
  DB_SECRET=()
fi

say "3/6  Storage for the worker (repository mirrors and test environments)"
if "$FLY" volumes list --app "$APP" 2>/dev/null | grep -q secondlook_data; then
  echo "volume already exists"
else
  "$FLY" volumes create secondlook_data --size 30 --region "$REGION" --app "$APP" --yes
fi

say "4/6  Secrets"
DASHBOARD_TOKEN="$(openssl rand -hex 16)"
"$FLY" secrets set --app "$APP" --stage \
  OPENROUTER_API_KEY="$OPENROUTER_API_KEY" \
  DASHBOARD_TOKEN="$DASHBOARD_TOKEN" \
  SESSION_SECRET="$(openssl rand -hex 32)" \
  PUBLIC_URL="https://$APP.fly.dev" \
  ${SECONDLOOK_MODEL:+SECONDLOOK_MODEL="$SECONDLOOK_MODEL"} \
  "${DB_SECRET[@]}" >/dev/null
echo "stored"

say "5/6  Deploying (builds the image on Fly's builders; takes a few minutes)"
"$FLY" deploy --app "$APP" --config fly.toml --remote-only --ha=false

say "6/6  Starting one web machine and one worker"
"$FLY" scale count web=1 worker=1 --app "$APP" --yes

cat <<EOF

Second Look is running at https://$APP.fly.dev

Last step, in your browser (creates the GitHub App and connects it):
  https://$APP.fly.dev/setup?token=$DASHBOARD_TOKEN

Keep this dashboard token; it opens the dashboard and the setup page:
  $DASHBOARD_TOKEN
EOF
