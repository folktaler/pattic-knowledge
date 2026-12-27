#!/usr/bin/env bash
# Puts the pattic branch on https://pattic.folktaler.com. Run it on the mini. It stops at the first failure.
#   deploy.sh --dry-run   print every step, change nothing and contact nothing
#   deploy.sh             the same steps for real; the first run also creates the folder, the secrets and the login
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/common.sh"
case ${1:-} in
    '') ;;
    --dry-run) DRY=1 ;;
    *) stop "usage: deploy.sh [--dry-run]" ;;
esac

THINKPAD=aikyam@thinkpad
IMAGE=ghcr.io/folktaler/pattic-knowledge
TYPST=$HOME/_work/typst_pattic.json
CADDY=/opt/scribe/caddy.d
# Free memory thinkpad needs before a build (deploy-house rule): 12000 until a build's peak is recorded there, 4000 if
# that peak is under 4 GB. PATTIC_BUILD_MB sets another figure for one run.
NEED_MB=${PATTIC_BUILD_MB:-12000}

thinkpad_free() { ssh -n -o BatchMode=yes "$THINKPAD" free -m | awk '/^Mem:/ {print $7}'; }

wait_for_memory() {
    local free try
    for try in 1 2 3 4 5 6 7 8 9 10 11; do
        free=$(thinkpad_free)
        echo "thinkpad has $free MB available, the build needs $NEED_MB"
        if [ "$free" -ge "$NEED_MB" ]; then return 0; fi
        [ "$try" = 11 ] || sleep 120
    done
    docker --context thinkpad ps --format '{{.Names}}  {{.Status}}'
    stop "Still short of memory after 20 minutes. The list above is what runs on thinkpad."
}

build() {
    local before sampler lowest code=0
    before=$(thinkpad_free)
    while sleep 5; do thinkpad_free; done >"$WORK/free" 2>/dev/null &
    sampler=$!
    docker --context thinkpad build -f "$WORK/source/pattic/deploy/Dockerfile" -t "$IMAGE:$SHA" "$WORK/source" || code=$?
    kill "$sampler" 2>/dev/null || true
    wait "$sampler" 2>/dev/null || true
    [ "$code" = 0 ] || return "$code"
    lowest=$(sort -n "$WORK/free" | sed -n 1p)
    echo "Peak memory of the build: about $((before - ${lowest:-$before})) MB (sampled every 5 seconds)"
}

new_login() {
    if [ ! -e "$LOGIN" ]; then
        box "[ ! -e $CADDY/pattic-knowledge.users.inc ] || { echo 'The box has a password hash but $LOGIN is missing' >&2; exit 1; }"
        python3 - "$LOGIN" "https://$SITE" <<'PY'
import json, os, secrets, sys
with open(os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
    json.dump({'url': sys.argv[2], 'user': 'pattic', 'password': secrets.token_urlsafe(24)}, f, indent=2)
PY
    fi
    json "$LOGIN" password | box_input "$HASH_SCRIPT"
}

verify() {
    local code styles
    # A new certificate can take a minute, so failed connections are tried again.
    code=$(curl -sS -o /dev/null -D "$WORK/headers" -w '%{http_code}' --retry 12 --retry-delay 5 --retry-all-errors "https://$SITE/")
    [ "$code" = 401 ] || stop "Without the password the site answered $code, not 401"
    noindex "the 401"
    site / -D "$WORK/headers" -o "$WORK/home"
    noindex "the home page"
    grep -q PATTIC "$WORK/home" || stop "The home page does not show PATTIC"
    styles=$(grep -o '/static/[^"]*\.css' "$WORK/home" | sort | sed -n 1p)
    site "$styles" -o /dev/null
    site /sitemap.xml -D "$WORK/headers" -o "$WORK/sitemap"
    noindex "the sitemap"
    grep -q "<loc>https://$SITE/</loc>" "$WORK/sitemap" || stop "The sitemap does not use https://$SITE"
    echo "401 without the password; with it the home page, its styles and the sitemap; X-Robots-Tag on all of them"
}
noindex() {
    [ "$(tr -d '\r' <"$WORK/headers" | grep -ic '^x-robots-tag: noindex, nofollow$')" = 1 ] || stop "No X-Robots-Tag on $1"
}

# Both read their input first, also when they then keep what is there: a reader that leaves early fails the sender.
SECRETS_SCRIPT="umask 077
mkdir -p $DIR/backups
cd $DIR
read -r typst
if [ ! -s .env ]; then
    django=\$(openssl rand -hex 32)
    fernet=\$(openssl rand -base64 32 | tr '+/' '-_')
    postgres=\$(openssl rand -hex 24)
    printf '%s\n' \"DJANGO_SECRET_KEY=\$django\" \"SECRETS_KEY=\$fernet\" \"POSTGRES_PASSWORD=\$postgres\" \"PATTIC_TYPST_KEY=\$typst\" >.env.new
    mv .env.new .env
fi"
HASH_SCRIPT="umask 077
cd $CADDY
read -r password
if [ ! -s pattic-knowledge.users.inc ]; then
    hash=\$(printf '%s\n' \"\$password\" | docker exec -i directus-caddy-1 caddy hash-password)
    [ -n \"\$hash\" ]
    printf 'pattic %s\n' \"\$hash\" >$DIR/users.new
    mv $DIR/users.new pattic-knowledge.users.inc
fi"

step "1. The address points at the box"
if [ "$DRY" ]; then echo "  dig +short $SITE, which must answer $BOX_IP"
else
    [ "$(dig +short @1.1.1.1 "$SITE" A)" = "$BOX_IP" ] || stop "$SITE does not point at $BOX_IP yet: apply the DNS record first"
fi

step "2. Fetch the pattic branch from GitHub and export it"
REPO=$(cd "$HERE/../.." && pwd)
run git -C "$REPO" fetch --quiet github pattic
SHA=$(git -C "$REPO" rev-parse --short github/pattic)
echo "Commit $SHA"
mkdir "$WORK/source"
if [ "$DRY" ]; then echo "  git archive github/pattic, unpacked into an empty folder"
else git -C "$REPO" archive github/pattic | tar -x -C "$WORK/source"; fi

step "3. Wait until thinkpad has $NEED_MB MB of memory available (up to 20 minutes)"
if [ "$DRY" ]; then echo "  ssh $THINKPAD free -m, every 2 minutes"; else wait_for_memory; fi

step "4. Build $IMAGE:$SHA on thinkpad"
if [ "$DRY" ]; then echo "  docker --context thinkpad build -f pattic/deploy/Dockerfile -t $IMAGE:$SHA <exported folder>"; else build; fi

step "5. Push it, check that the package is private, and pull it on the box"
run docker --context thinkpad push "$IMAGE:$SHA"
if [ "$DRY" ]; then echo "  gh api users/folktaler/packages/container/pattic-knowledge, which must say private"
else
    [ "$(gh api users/folktaler/packages/container/pattic-knowledge --jq .visibility)" = private ] ||
        stop "The package on ghcr.io is not private: make it private before going on"
fi
run docker -H "ssh://$BOX" pull "$IMAGE:$SHA"

step "6. First run only: folder, secrets and test login (kept when they exist)"
if [ "$DRY" ]; then
    box "$SECRETS_SCRIPT"
    echo "  write $LOGIN (mode 600) with a new password, and send the password to the box for hashing"
    box "$HASH_SCRIPT"
else
    json "$TYPST" key | box_input "$SECRETS_SCRIPT"
    new_login
fi

step "7. Copy the compose and Caddy files"
run scp -q "$WORK/source/pattic/deploy/compose.yaml" "$WORK/source/pattic/deploy/pattic-knowledge.caddy" "$BOX:$DIR/"

step "8. Start the database and back it up"
box "umask 077
cd $DIR
docker compose up -d --wait --wait-timeout 120 pattic-knowledge-db
docker compose exec -T pattic-knowledge-db pg_dump -Fc -U pattic pattic >backups/before-deploy-$STAMP.dump"

step "9. Migrate, create the cache tables, seed what is missing (static files are in the image)"
box "cd $DIR
export PATTIC_IMAGE=$IMAGE:$SHA
docker compose run --rm -T pattic-knowledge sh -c 'sh docker/init.sh && python manage.py setup_pattic'"

step "10. Start the site and empty the page cache, which names the earlier static files"
box "cd $DIR
export PATTIC_IMAGE=$IMAGE:$SHA
docker compose up -d --no-build --wait --wait-timeout 180
docker compose exec -T pattic-knowledge python manage.py shell -c 'from django.core.cache import cache; cache.clear()'"

step "11. Caddy: put the file in place, check the whole configuration, reload"
# The import of a missing .inc file, or any error in this file, would stop Caddy for every site on the box at its next
# start. So the earlier file goes back, or this one is taken away, unless Caddy accepts it.
box "cd $CADDY
test -s pattic-knowledge.users.inc
rm -f $DIR/earlier.caddy
[ ! -e pattic-knowledge.caddy ] || cp pattic-knowledge.caddy $DIR/earlier.caddy
cp $DIR/pattic-knowledge.caddy pattic-knowledge.caddy
if ! { docker exec directus-caddy-1 caddy validate --config /etc/caddy/Caddyfile &&
       docker exec directus-caddy-1 caddy reload --config /etc/caddy/Caddyfile; }; then
    if [ -e $DIR/earlier.caddy ]; then cp $DIR/earlier.caddy pattic-knowledge.caddy; else rm pattic-knowledge.caddy; fi
    echo 'Caddy refused the configuration. The file is as it was before this run.' >&2
    exit 1
fi"

step "12. Verify https://$SITE"
if [ "$DRY" ]; then echo "  without the password: 401. With it: 200, PATTIC on the home page, styles, sitemap. X-Robots-Tag on each"
else verify; fi

step "13. Keep the earlier live image as rollback-$STAMP, and make $SHA the live one"
# Only now, so that after a failed run the live image is still the last one that passed every check.
box "if docker image inspect pattic-knowledge:live >/dev/null 2>&1; then
    docker tag pattic-knowledge:live pattic-knowledge:rollback-$STAMP
else
    echo 'First deploy: no earlier image to keep'
fi
docker tag $IMAGE:$SHA pattic-knowledge:live"

step "Done"
echo "Commit $SHA. The way back is in pattic/deploy/README.md, with rollback-$STAMP."
