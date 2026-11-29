#!/bin/sh
# Production deploy, run from the checkout. First-time setup:
#   git -c "http.extraHeader=Authorization: token <token>" clone https://gitea.samagata.org/mosaic/india-grants.git
#   cd india-grants && cp .env.example .env   # production values, incl. GITEA_HTTPS_TOKEN
# Usage: ./deploy.sh [ref]   (a tag, branch or commit; defaults to the remote's default branch)
set -eu

# Wrapped in a function so the shell parses it fully before checkout replaces this file.
main() {
    cd "$(dirname "$0")"

    # Read only the token rather than sourcing .env, which may hold values the shell would misparse.
    token=$(sed -n 's/^GITEA_HTTPS_TOKEN=//p' .env | tr -d '"'"'")
    [ -n "$token" ] || { echo 'GITEA_HTTPS_TOKEN is not set in .env' >&2; exit 1; }

    # A per-command header keeps the token out of .git/config and `git remote -v`.
    git -c "http.extraHeader=Authorization: token $token" fetch --tags --prune origin

    # Refuses to overwrite local changes in the checkout.
    git checkout --detach "${1:-origin/HEAD}"
    echo "Deploying $(git describe --tags --always)"

    docker compose up -d --build --remove-orphans
    # Code is mounted, not built in, so recreate the app services to load it. Postgres keeps running
    # (a job server droplet may be connected).
    docker compose up -d --no-deps --force-recreate $(docker compose config --services | grep -vx postgres)

    # Drop superseded image layers so the small droplet's disk doesn't fill up.
    docker image prune -f
}

main "$@"
