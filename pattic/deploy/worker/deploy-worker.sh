#!/usr/bin/env bash
# Puts the Worker of pattic.org in place and takes it away. README.md says when to use which.
#   deploy-worker.sh status        show which Worker holds the route pattic.org/*; changes nothing
#   deploy-worker.sh preview       deploy pattic-router-preview, on workers.dev only
#   deploy-worker.sh preview-off   remove it
#   deploy-worker.sh upload        upload pattic-router and leave the route: pattic.org changes only if pattic-router holds the route already
#   deploy-worker.sh on            give pattic-router the route, so pattic.org changes; uploads it first unless it runs this code already
#   deploy-worker.sh off           give the route back to pattic-org-forum, which held it before
# It never makes or removes a route, and never removes pattic-org-forum or pattic-router.
set -euo pipefail
cd "$(dirname "$0")"
KEYS=$HOME/_work/cloudflare-pattic.json
API=https://api.cloudflare.com/client/v4
PATTERN='pattic.org/*'
OURS=pattic-router
EARLIER=pattic-org-forum
CODE=(worker.mjs routes.mjs back-soon.mjs wrangler.jsonc) # What an upload is made of.
SPREAD=120 # Seconds. Cloudflare needs up to 2 minutes to bring a new Worker to all its data centres.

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
# Sets RUNNING, the version that gets all visits, and SINCE, when that began, in seconds since 1970. They are empty when unknown.
no_rollout() {
    local answer body versions latest='.result.deployments | max_by(.created_on)'
    RUNNING='' SINCE=''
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
    [ "$versions" = 1 ] || return 0
    RUNNING=$(jq -r "$latest"' | .versions[0] | select(.percentage == 100) | .version_id | strings' <<<"$body") || RUNNING=
    SINCE=$(jq -r "$latest"' | .created_on | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601' <<<"$body" 2>/dev/null) || SINCE=
}

# The same files give the same hash. An upload carries it as its version tag.
code_hash() { shasum -a 256 "${CODE[@]}" | shasum -a 256 | cut -c1-64; }

# Whether version RUNNING of the Worker $1 was uploaded from the files that are here now. When Cloudflare does not say, it was not.
runs_this_code() {
    local version
    [ -n "$RUNNING" ] || return 1
    version=$(api "$API/accounts/$ACCOUNT/workers/workers/$1/versions/$RUNNING") || return 1
    jq -e --arg hash "$HASH" '.result.annotations["workers/tag"] == $hash' <<<"$version" >/dev/null
}

# Waits until the running version is SPREAD seconds old.
let_it_spread() {
    local now left
    now=$(date +%s)
    left=$((SPREAD - (now - ${SINCE:-$now})))
    [ "$left" -le "$SPREAD" ] || left=$SPREAD
    [ "$left" -gt 0 ] || return 0
    echo "Waiting $left seconds before the route moves: Cloudflare needs up to 2 minutes to bring a new version to all its data centres."
    sleep "$left"
}

# Uploads the Worker $1, and stops unless Cloudflare then runs the version that this run made: wrangler can also end well without an upload.
# It has no terminal here, so it cannot ask. With --strict it then stops where the upload would override settings made elsewhere. Its other
# questions it answers with yes, also the one about replacing a rollout, so no_rollout comes first.
upload() {
    local version deployments try
    no_rollout "$1"
    wrangler deploy --strict --tag "$HASH" "$2" </dev/null
    version=$(jq -er --arg name "$1" 'select(.type == "deploy" and .worker_name == $name) | .version_id | strings | select(. != "")' "$EMPTY/output") ||
        stop "wrangler uploaded no version of $1. Nothing else was done."
    for try in 1 2 3 4 5; do
        deployments=$(api "$API/accounts/$ACCOUNT/workers/scripts/$1/deployments") || deployments= # A failed try.
        if jq -e --arg version "$version" '.result.deployments | max_by(.created_on).versions | map([.version_id, .percentage]) == [[$version, 100]]' \
            <<<"$deployments" >/dev/null; then
            echo "Cloudflare runs version $version of $1."
            SINCE=$(date +%s)
            return
        fi
        [ "$try" = 5 ] || sleep 2
    done
    stop "The upload of $1 succeeded, version $version, but Cloudflare did not confirm that it runs. The route was not moved. If $1 already had the route, the new version may be live."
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
HASH=$(code_hash)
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
        no_rollout "$OURS"
        if runs_this_code "$OURS"; then
            echo "$OURS runs this code already, version $RUNNING. Nothing was uploaded."
        else
            upload "$OURS" --env=
        fi
        if [ "$(holder)" != "$OURS" ]; then
            let_it_spread
            read_route # Somebody may have changed it meanwhile.
            known_holder
        fi
        give_route_to "$OURS" ;;
    off)
        read_route
        show Before
        known_holder
        give_route_to "$EARLIER" ;;
esac
