#!/usr/bin/env bash
# Puts the Worker of pattic.org in place and takes it away. README.md says when to use which.
#   deploy-worker.sh preview       deploy pattic-router-preview, on workers.dev only
#   deploy-worker.sh preview-off   remove it
#   deploy-worker.sh on            deploy pattic-router with its route: pattic.org changes at once
#   deploy-worker.sh off           remove the route: everything on pattic.org is Ghost's again
set -euo pipefail
cd "$(dirname "$0")"
KEYS=$HOME/_work/cloudflare-pattic.json
API=https://api.cloudflare.com/client/v4

stop() { echo "$1" >&2; exit 1; }

key() {
    jq -er --arg name "$1" '.[$name] | strings | select(test("^[^[:space:]]+$"))' "$KEYS" 2>/dev/null || stop "No $1 in $KEYS. Nothing was done."
}

# wrangler falls back to a login saved in the home folder, and prefers a CLOUDFLARE_API_KEY to the token. So it gets an empty home folder,
# no .env file, and no variables but these.
wrangler() {
    env -i PATH="$PATH" TERM="${TERM:-dumb}" HOME="$EMPTY" npm_config_cache="$HOME/.npm" WRANGLER_SEND_METRICS=false \
        CLOUDFLARE_API_TOKEN="$TOKEN" CLOUDFLARE_ACCOUNT_ID="$ACCOUNT" npx --yes wrangler@4.177.0 "$@" --env-file /dev/null
}

# The token goes in on stdin, where the list of processes does not show it.
api() { printf 'Authorization: Bearer %s' "$TOKEN" | curl -fsS --max-time 30 -H @- "$@"; }

case ${1:-} in
    preview | preview-off | on | off) ;;
    *) stop "usage: deploy-worker.sh preview | preview-off | on | off" ;;
esac
TOKEN=$(key token)
ACCOUNT=$(key account_id)
ZONE=$(key zone_id)
EMPTY=$(mktemp -d)
trap 'rm -rf "$EMPTY"' EXIT

case $1 in
    preview)
        node --test worker.test.mjs
        wrangler deploy --env preview ;;
    preview-off) wrangler delete --env preview ;;
    on)
        node --test worker.test.mjs
        wrangler deploy --env= ;;
    off)
        routes=$(api "$API/zones/$ZONE/workers/routes")
        id=$(jq -er '.result[] | select(.pattern == "pattic.org/*" and .script == "pattic-router") | .id' <<<"$routes") ||
            stop "The zone has no route pattic.org/* to pattic-router. Nothing was done."
        api -X DELETE "$API/zones/$ZONE/workers/routes/$id" >/dev/null
        echo "The route pattic.org/* is gone. pattic.org is Ghost's." ;;
esac
