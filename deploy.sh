#!/bin/sh
# Production deploy. Put this script and the production .env (incl. GITEA_HTTPS_TOKEN) in a deploy
# directory; the repository is checked out in its app/ subdirectory, which nothing else should edit.
# Usage: ./deploy.sh [ref]   (a tag, branch or commit; defaults to the remote's default branch)
set -eu

REPO=https://gitea.samagata.org/mosaic/india-grants.git
cd "$(dirname "$0")"

# Read only the token rather than sourcing .env, which may hold values the shell would misparse.
token=$(sed -n 's/^GITEA_HTTPS_TOKEN=//p' .env | tr -d '"'"'")
[ -n "$token" ] || { echo 'GITEA_HTTPS_TOKEN is not set in .env' >&2; exit 1; }
# Gitea's git endpoint takes the token as the Basic auth username. A per-command header keeps it out of
# .git/config and `git remote -v`; no prompt, so a rejected token fails instead of asking for a password.
auth="http.extraHeader=Authorization: Basic $(printf '%s:x-oauth-basic' "$token" | base64 | tr -d '\n')"
export GIT_TERMINAL_PROMPT=0

[ -d app/.git ] || git -c "$auth" clone -q "$REPO" app
cd app
git -c "$auth" fetch -q --tags --prune origin
git -c "$auth" remote set-head origin --auto >/dev/null
# Forced: app/ is only ever changed by this script. Ignored files (.env, media/, static/) are kept.
git checkout -q -f --detach "${1:-origin/HEAD}"
cp ../.env .env
echo "Deploying $(git describe --tags --always)"

docker compose up -d --build --remove-orphans
# Code is mounted, not built in, so recreate the app services to load it. Postgres keeps running
# (a job server droplet may be connected).
docker compose up -d --no-deps --force-recreate $(docker compose config --services | grep -vx postgres)

# Drop superseded image layers so the small droplet's disk doesn't fill up.
docker image prune -f
