#!/bin/sh
# Production deploy. Put this script and the production .env (incl. GITEA_HTTPS_TOKEN) in the
# deploy directory; the first run checks the repository out there.
# Usage: ./deploy.sh [ref]   (a tag, branch or commit; defaults to the remote's default branch)
set -eu

REPO=https://gitea.samagata.org/mosaic/india-grants.git

# Wrapped in a function so the shell parses it fully before checkout replaces this file.
main() {
    cd "$(dirname "$0")"

    # Read only the token rather than sourcing .env, which may hold values the shell would misparse.
    token=$(sed -n 's/^GITEA_HTTPS_TOKEN=//p' .env | tr -d '"'"'")
    [ -n "$token" ] || { echo 'GITEA_HTTPS_TOKEN is not set in .env' >&2; exit 1; }
    # Gitea's git endpoint takes the token as the Basic auth username. A per-command header keeps it out of
    # .git/config and `git remote -v`; no prompt, so a rejected token fails instead of asking for a password.
    auth="http.extraHeader=Authorization: Basic $(printf '%s:x-oauth-basic' "$token" | base64 | tr -d '\n')"
    export GIT_TERMINAL_PROMPT=0

    if [ ! -d .git ]; then
        git init -q
        git remote add origin "$REPO"
    fi
    # Until the first checkout succeeds, this script is untracked; let the checkout replace it.
    force=
    git rev-parse -q --verify HEAD >/dev/null || force=-f
    git -c "$auth" fetch --tags --prune origin
    git -c "$auth" remote set-head origin --auto >/dev/null

    # Otherwise refuses to overwrite local changes in the checkout.
    git checkout -q $force --detach "${1:-origin/HEAD}"
    echo "Deploying $(git describe --tags --always)"

    docker compose up -d --build --remove-orphans
    # Code is mounted, not built in, so recreate the app services to load it. Postgres keeps running
    # (a job server droplet may be connected).
    docker compose up -d --no-deps --force-recreate $(docker compose config --services | grep -vx postgres)

    # Drop superseded image layers so the small droplet's disk doesn't fill up.
    docker image prune -f
}

main "$@"
