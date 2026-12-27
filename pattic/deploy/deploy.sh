#!/usr/bin/env bash
# Puts the pattic branch on https://pattic.folktaler.com. Run it on the mini. It stops at the first failure.
#   deploy.sh --dry-run   print every step, change nothing and contact nothing
#   deploy.sh             the same steps for real; the first run also creates the folder and the secrets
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
SOURCE=https://github.com/folktaler/pattic-knowledge  # As in compose.yaml.
TYPST=$HOME/_work/typst_pattic.json
CADDY=/opt/scribe/caddy.d
# Free memory thinkpad needs before a build (deploy-house rule): 4000, as the measured peak is under 4 GB. The README
# has the figure. PATTIC_BUILD_MB sets another one for one run.
NEED_MB=${PATTIC_BUILD_MB:-4000}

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

verify() {
    local styles code path
    get / home
    if has_password; then
        code=$(curl -sS --max-time 60 -o /dev/null -w '%{http_code}' "https://$SITE/")
        [ "$code" = 401 ] || stop "Without the password the site answered $code, not 401"
    fi
    grep -q PATTIC "$WORK/home" || stop "The home page does not show PATTIC"
    grep -qF "href=\"$SOURCE\"" "$WORK/home" || stop "The home page has no link to the source code"
    styles=$(grep -o '/static/[^"]*\.css' "$WORK/home" | sort | sed -n 1p)
    get "$styles" styles
    get /sitemap.xml sitemap
    grep -q "<loc>https://$PUBLIC/</loc>" "$WORK/sitemap" || stop "The sitemap does not use https://$PUBLIC"
    echo "200 for the home page with the link to its source code, its styles and the sitemap, with X-Robots-Tag on each"
    if [ "$INDEXING" ]; then
        get /robots.txt robots
        grep -qx "Sitemap: https://$PUBLIC/knowledge-sitemap.xml" "$WORK/robots" || stop "robots.txt does not name the sitemap"
        for path in / "$styles" /knowledge-sitemap.xml /robots.txt; do get_for_worker "$path"; done
        echo "200 for the same with /robots.txt when asked for $PUBLIC, as the Worker does, with X-Robots-Tag on none"
    fi
}
# fetch PATH FILE [HEADER]: it must answer 200. A new certificate can take a minute, so a failure is tried again.
fetch() {
    local code
    code=$(site -o "$WORK/$2" -D "$WORK/headers" -w '%{http_code}' --retry 12 --retry-delay 5 --retry-all-errors ${3:+-H "$3"} "https://$SITE$1")
    [ "$code" = 200 ] || stop "$1 answered $code, not 200"
}
# As the Worker asks: no answer may keep search engines out of the official host.
get_for_worker() {
    fetch "$1" worker "X-Pattic-Host: $PUBLIC"
    # The file holds the headers of every try. Only those of the last one count.
    [ "$(awk '/^HTTP\// {n = 0} tolower($0) ~ /^x-robots-tag:/ {n++} END {print n + 0}' "$WORK/headers")" = 0 ] || stop "X-Robots-Tag on $1 for $PUBLIC"
}
# get PATH FILE: it must answer 200 with one X-Robots-Tag.
get() {
    fetch "$1" "$2"
    [ "$(tr -d '\r' <"$WORK/headers" | awk '/^HTTP\// {n = 0} tolower($0) == "x-robots-tag: noindex, nofollow" {n++} END {print n}')" = 1 ] ||
        stop "No X-Robots-Tag on $1"
}

# Reads its input first, also when it then keeps what is there: a reader that leaves early fails the sender.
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

step "1. The address points at the box, and the source code is public"
if [ "$DRY" ]; then echo "  dig +short $SITE, which must answer $BOX_IP, and $SOURCE, which must answer 200"
else
    [ "$(dig +short @1.1.1.1 "$SITE" A)" = "$BOX_IP" ] || stop "$SITE does not point at $BOX_IP yet: apply the DNS record first"
    [ "$(curl -sS --max-time 60 -o /dev/null -w '%{http_code}' "$SOURCE")" = 200 ] || stop "$SOURCE is not public: the site must link to its source code"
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

step "6. First run only: folder and secrets (kept when they exist)"
if [ "$DRY" ]; then box "$SECRETS_SCRIPT"; else json "$TYPST" key | box_input "$SECRETS_SCRIPT"; fi

step "7. Copy the compose and Caddy files"
run scp -q "$WORK/source/pattic/deploy/compose.yaml" "$WORK/source/pattic/deploy/pattic-knowledge.caddy" "$BOX:$DIR/"

step "8. Start the database and back it up"
box "umask 077
cd $DIR
docker compose up -d --wait --wait-timeout 120 pattic-knowledge-db
docker compose exec -T pattic-knowledge-db pg_dump -Fc -U pattic pattic >backups/before-deploy-$STAMP.dump"

step "9. Migrate, create the cache tables, seed what is missing, and look for the link to the source code on the home page"
# In containers of their own, while the earlier image still answers visitors. Static files are in the image. The query keeps
# the page apart from a cached one.
box "cd $DIR
export PATTIC_IMAGE=$IMAGE:$SHA
docker compose run --rm -T pattic-knowledge sh -c 'sh docker/init.sh && python manage.py setup_pattic'
home=\$(docker compose run --rm -T pattic-knowledge python manage.py shell -v0 -c 'from django.test import Client
print(Client(SERVER_NAME=\"localhost\").get(\"/?deploy=$STAMP-$$\").content.decode())')
[[ \$home == *'href=\"$SOURCE\"'* ]] || { echo 'The home page has no link to the source code' >&2; exit 1; }"

step "10. Start the site and empty the page cache, which names the earlier static files"
box "cd $DIR
export PATTIC_IMAGE=$IMAGE:$SHA
docker compose up -d --no-build --wait --wait-timeout 180
docker compose exec -T pattic-knowledge python manage.py shell -c 'from django.core.cache import cache; cache.clear()'"

step "11. Caddy: put the file in place, check the whole configuration, reload"
# The site itself says what .env makes of it: its official host, or -, and whether search engines are let in.
LAUNCH="cd $DIR
docker compose exec -T pattic-knowledge python manage.py shell -v0 -c 'from django.conf import settings
print(settings.PATTIC_PUBLIC_HOST or \"-\", settings.PATTIC_INDEXING)'"
PUBLIC=$SITE INDEXING=
if [ "$DRY" ]; then box "$LAUNCH"
else
    said=$(box "$LAUNCH")
    [[ $said =~ ^([a-z0-9.-]+)\ (True|False)$ ]] || stop "The site did not say whether search engines are let in"
    [ "${BASH_REMATCH[1]}" = - ] || PUBLIC=${BASH_REMATCH[1]}
    [ "${BASH_REMATCH[2]}" = False ] || INDEXING=1
    echo "Official host: $PUBLIC. Open to search engines: ${BASH_REMATCH[2]}"
fi
# An error in this file would stop Caddy for every site on the box at its next start. So the earlier file goes back, or this
# one is taken away, unless Caddy accepts it.
box "cd $CADDY
rm -f $DIR/earlier.caddy
[ ! -e pattic-knowledge.caddy ] || cp pattic-knowledge.caddy $DIR/earlier.caddy
${INDEXING:+sed -i 's/header X-Robots-Tag/header @elsewhere X-Robots-Tag/' $DIR/pattic-knowledge.caddy}
cp $DIR/pattic-knowledge.caddy pattic-knowledge.caddy
if ! { docker exec directus-caddy-1 caddy validate --config /etc/caddy/Caddyfile &&
       docker exec directus-caddy-1 caddy reload --config /etc/caddy/Caddyfile; }; then
    if [ -e $DIR/earlier.caddy ]; then cp $DIR/earlier.caddy pattic-knowledge.caddy; else rm pattic-knowledge.caddy; fi
    echo 'Caddy refused the configuration. The file is as it was before this run.' >&2
    exit 1
fi"

step "12. Verify https://$SITE"
if [ "$DRY" ]; then echo "  200, PATTIC and the link to the source code on the home page, its styles, the sitemap. X-Robots-Tag on each"
else
    # For one case only: this run let search engines in, and the file before it did not. Never over a file that asks for a password.
    UNDO="cd $CADDY
says() {
    if grep -q '^[[:space:]]*header X-Robots-Tag ' pattic-knowledge.caddy; then echo \"\$1 The site sends noindex on every answer.\"
    elif grep -q '^[[:space:]]*header @elsewhere X-Robots-Tag ' pattic-knowledge.caddy; then
        echo \"\$1 The site sends noindex on every answer, except to the Worker for pattic.org.\"
    else echo \"\$1 The site does not send noindex.\"; fi
}
if [ ! -e $DIR/earlier.caddy ] || ! grep -q '^[[:space:]]*header X-Robots-Tag ' $DIR/earlier.caddy ||
        grep -qE '^[[:space:]]*(header X-Robots-Tag |basic_auth)' pattic-knowledge.caddy; then
    says 'Caddy keeps the file of this run.'
    exit 0
fi
cp pattic-knowledge.caddy $DIR/current.caddy
cp $DIR/earlier.caddy pattic-knowledge.caddy
if docker exec directus-caddy-1 caddy validate --config /etc/caddy/Caddyfile &&
        docker exec directus-caddy-1 caddy reload --config /etc/caddy/Caddyfile; then
    says 'Caddy has the file from before this run again.'
else
    cp $DIR/current.caddy pattic-knowledge.caddy
    says 'Caddy refused the file from before this run and keeps the file of this run.'
fi"
    verify
    UNDO=
fi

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
