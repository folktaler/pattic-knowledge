#!/usr/bin/env bash
# Puts the Worker of pattic.org in place and takes it away. README.md says when to use which.
#   deploy-worker.sh status        show which Worker holds the route pattic.org/*; changes nothing
#   deploy-worker.sh preview       deploy pattic-router-preview, on workers.dev only
#   deploy-worker.sh preview-off   remove it
#   deploy-worker.sh on            upload pattic-router and give it the route: pattic.org changes at once
#   deploy-worker.sh off           give the route back to pattic-org-forum, which held it before
# It never makes or removes a route, and never removes pattic-org-forum or pattic-router.
set -euo pipefail
cd "$(dirname "$0")"
KEYS=$HOME/_work/cloudflare-pattic.json
API=https://api.cloudflare.com/client/v4
PATTERN='pattic.org/*'
OURS=pattic-router
EARLIER=pattic-org-forum

stop() { echo "$1" >&2; exit 1; }

key() {
    jq -er --arg name "$1" '.[$name] | strings | select(test("^[^[:space:]]+$"))' "$KEYS" 2>/dev/null || stop "No $1 in $KEYS. Nothing was done."
}

# wrangler falls back to a login saved in the home folder, and prefers a CLOUDFLARE_API_KEY to the token. So it gets an empty home folder,
# no .env file, and no variables but these.
wrangler() {
    env -i PATH="$PATH" TERM="${TERM:-dumb}" HOME="$EMPTY" npm_config_cache="$HOME/.npm" WRANGLER_SEND_METRICS=false WRANGLER_OUTPUT_FILE_PATH="$EMPTY/output" \
        CLOUDFLARE_API_TOKEN="$TOKEN" CLOUDFLARE_ACCOUNT_ID="$ACCOUNT" npx --yes wrangler@4.177.0 "$@" --env-file /dev/null
}

# The token goes in on stdin, where the list of processes does not show it.
api() { printf 'Authorization: Bearer %s' "$TOKEN" | curl -fsS --max-time 30 -H @- "$@"; }

# Uploads the Worker $1, and stops unless Cloudflare then runs the version that this run made. wrangler can also end well without an upload,
# when a question of its own is answered with no. It is not asked any here: --strict makes it stop where it would ask.
upload() {
    local version deployments try
    wrangler deploy --strict "$2" </dev/null
    version=$(jq -er --arg name "$1" 'select(.type == "deploy" and .worker_name == $name) | .version_id | strings | select(. != "")' "$EMPTY/output") ||
        stop "wrangler uploaded no version of $1. Nothing else was done."
    for try in 1 2 3 4 5; do
        deployments=$(api "$API/accounts/$ACCOUNT/workers/scripts/$1/deployments")
        if jq -e --arg version "$version" '.result.deployments | max_by(.created_on).versions | map([.version_id, .percentage]) == [[$version, 100]]' \
            <<<"$deployments" >/dev/null; then
            echo "Cloudflare runs version $version of $1."
            return
        fi
        [ "$try" = 5 ] || sleep 2
    done
    stop "Cloudflare does not run version $version of $1. Nothing else was done."
}

# Sets ROUTE, as Cloudflare has it now.
read_route() {
    local routes
    routes=$(api "$API/zones/$ZONE/workers/routes")
    ROUTE=$(jq -ce --arg pattern "$PATTERN" '.result[] | select(.pattern == $pattern)' <<<"$routes") || stop "The zone has no route $PATTERN."
}
holder() { jq -r '.script // "no Worker"' <<<"$ROUTE"; }
show() { echo "$1: the route $PATTERN is held by $(holder) (fail open: $(jq -r '.request_limit_fail_open' <<<"$ROUTE"))"; }

known_holder() {
    case $(holder) in
        "$OURS" | "$EARLIER") ;;
        *) stop "That is neither $OURS nor $EARLIER. Nothing was done." ;;
    esac
}

# The same route with another Worker. Its other settings go along, so that they stay as they are.
give_route_to() {
    local id body
    if [ "$(holder)" != "$1" ]; then
        id=$(jq -er .id <<<"$ROUTE")
        body=$(jq -c --arg script "$1" 'del(.id) | .script = $script' <<<"$ROUTE")
        api -X PUT -H 'Content-Type: application/json' --data "$body" "$API/zones/$ZONE/workers/routes/$id" >/dev/null
    fi
    read_route
    show After
    [ "$(holder)" = "$1" ] || stop "FAILED. It should be $1."
}

case ${1:-} in
    status | preview | preview-off | on | off) ;;
    *) stop "usage: deploy-worker.sh status | preview | preview-off | on | off" ;;
esac
TOKEN=$(key token)
ACCOUNT=$(key account_id)
ZONE=$(key zone_id)
EMPTY=$(mktemp -d)
trap 'rm -rf "$EMPTY"' EXIT

case $1 in
    status)
        read_route
        show Now ;;
    preview)
        node --test worker.test.mjs
        upload "$OURS-preview" --env=preview ;;
    preview-off) wrangler delete --env preview ;;
    on)
        read_route
        show Before
        known_holder
        node --test worker.test.mjs
        upload "$OURS" --env=
        give_route_to "$OURS" ;;
    off)
        read_route
        show Before
        known_holder
        give_route_to "$EARLIER" ;;
esac
