#!/usr/bin/env bash
# Puts the Worker of pattic.org in place and takes it away. README.md says when to use which.
#   deploy-worker.sh status        show which Worker holds the route pattic.org/*; changes nothing
#   deploy-worker.sh preview       deploy pattic-router-preview, on workers.dev only
#   deploy-worker.sh preview-off   remove it
#   deploy-worker.sh upload        upload pattic-router and leave the route: visitors get the new version only if pattic-router holds the route already
#   deploy-worker.sh on            upload pattic-router, wait 2 minutes and give it the route: pattic.org changes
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

# The same, but prints every answer, with its status on the last line.
ask() { printf 'Authorization: Bearer %s' "$TOKEN" | curl -sS --max-time 30 -w '\n%{http_code}' -H @- "$@"; }

# Stops when Cloudflare divides the visits to the Worker $1 between versions, or when it cannot tell. A Worker that is not there yet is fine.
no_rollout() {
    local answer body versions
    answer=$(ask "$API/accounts/$ACCOUNT/workers/scripts/$1/deployments") || answer=
    body=${answer%$'\n'*}
    case ${answer##*$'\n'} in
        200) versions=$(jq -er '.result.deployments | arrays | if length == 0 then 0 else max_by(.created_on).versions | arrays | length end' <<<"$body") || versions=unknown ;;
        404) versions=$(jq -er 'if any(.errors[]; .code == 10007 or .code == 10090) then 0 else "unknown" end' <<<"$body") || versions=unknown ;;
        *) versions=unknown ;;
    esac
    case $versions in
        0 | 1) ;;
        unknown) stop "Cloudflare did not say which version of $1 it runs. Nothing was uploaded." ;;
        *) stop "Cloudflare divides the visits to $1 between $versions versions. Finish that rollout first. Nothing was uploaded." ;;
    esac
}

# Whether Cloudflare runs version $2 of the Worker $1 for all visits. It asks up to 5 times.
runs() {
    local deployments try
    for try in 1 2 3 4 5; do
        deployments=$(api "$API/accounts/$ACCOUNT/workers/scripts/$1/deployments") || deployments= # A failed try.
        if jq -e --arg version "$2" '.result.deployments | max_by(.created_on).versions | map([.version_id, .percentage]) == [[$version, 100]]' \
            <<<"$deployments" >/dev/null; then
            echo "Cloudflare runs version $2 of $1."
            return
        fi
        [ "$try" = 5 ] || sleep 2
    done
    return 1
}

# Uploads the Worker $1, sets VERSION, and stops unless Cloudflare then runs the version that this run made: wrangler can also end well without an upload.
# It has no terminal here, so it cannot ask. With --strict it then stops where the upload would override settings made elsewhere. Its other
# questions it answers with yes, also the one about replacing a rollout, so no_rollout comes first.
upload() {
    no_rollout "$1"
    wrangler deploy --strict "$2" </dev/null
    VERSION=$(jq -er --arg name "$1" 'select(.type == "deploy" and .worker_name == $name) | .version_id | strings | select(. != "")' "$EMPTY/output") ||
        stop "wrangler uploaded no version of $1. Nothing else was done."
    runs "$1" "$VERSION" ||
        stop "The upload of $1 succeeded, version $VERSION, but Cloudflare did not confirm that it runs. The route was not moved. If $1 already had the route, the new version may be live."
}

# Removes the preview, and stops unless Cloudflare then says that it does not exist. Not with "wrangler delete": that also looks for KV storage,
# which the token may not read, and fails after the Worker is gone. The name is written out, so that nothing else can be deleted here.
remove_preview() {
    local worker=$API/accounts/$ACCOUNT/workers/workers/pattic-router-preview deleted answer try
    deleted=$(ask -X DELETE "$worker") || deleted=
    for try in 1 2 3 4 5; do
        answer=$(ask "$worker") || answer= # A failed try.
        if [ "${answer##*$'\n'}" = 404 ] && jq -e 'any(.errors[]; .code == 10007)' <<<"${answer%$'\n'*}" >/dev/null 2>&1; then
            echo "pattic-router-preview is gone."
            return
        fi
        [ "$try" = 5 ] || sleep 2
    done
    stop "Cloudflare did not confirm that pattic-router-preview is gone. Its answer to the delete: ${deleted:-none}"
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

# Cloudflare needs up to 2 minutes to bring a new Worker to all its data centres. Others can change things meanwhile, so it checks again.
wait_for_the_move() {
    echo "Waiting 120 seconds before the route moves, so that Cloudflare can bring the new version to all its data centres."
    sleep 120
    runs "$OURS" "$VERSION" ||
        stop "Cloudflare did not confirm that it still runs version $VERSION of $OURS, the one uploaded in this run. The route was not moved."
    read_route
    [ "$(holder)" = "$EARLIER" ] ||
        stop "The route is now held by $(holder), no longer by $EARLIER. The route was not moved. Version $VERSION of $OURS stays uploaded."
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
    status | preview | preview-off | upload | on | off) ;;
    *) stop "usage: deploy-worker.sh status | preview | preview-off | upload | on | off" ;;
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
    preview-off) remove_preview ;;
    upload)
        node --test worker.test.mjs
        upload "$OURS" --env= ;;
    on)
        read_route
        show Before
        known_holder
        node --test worker.test.mjs
        upload "$OURS" --env=
        [ "$(holder)" = "$OURS" ] || wait_for_the_move
        give_route_to "$OURS" ;;
    off)
        read_route
        show Before
        known_holder
        give_route_to "$EARLIER" ;;
esac
