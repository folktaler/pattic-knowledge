# Shared by deploy.sh and load-data.sh.
# shellcheck shell=bash disable=SC2034
SITE=pattic.folktaler.com
BOX_IP=178.105.172.243
BOX=root@$BOX_IP
DIR=/opt/pattic-knowledge
LOGIN=$HOME/_work/pattic-test-site.json
STAMP=$(date +%Y%m%d-%H%M)
DRY=
STEP=
WORK=$(mktemp -d)

finish() {
    local code=$?
    trap - EXIT
    # shellcheck disable=SC2046
    kill $(jobs -p) 2>/dev/null || true
    rm -rf "$WORK"
    [ "$code" = 0 ] || echo "STOPPED (exit $code) at: ${STEP:-start}" >&2
    exit "$code"
}
trap finish EXIT

step() { STEP=$1; printf '\n== %s\n' "$1"; }
stop() { echo "$1" >&2; exit 1; }
# A command here, or a script on the box. A dry run prints it instead.
run() { if [ "$DRY" ]; then echo "  $*"; else "$@"; fi; }
box() { box_input "$1" </dev/null; }
box_input() {
    if [ "$DRY" ]; then printf '  on the box:\n%s\n' "$1"; else ssh -o BatchMode=yes "$BOX" "set -euo pipefail
$1"; fi
}
json() { python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$1" "$2"; }

# GET a path of the site with the test login, which goes in through stdin and so never shows in a process list.
site() {
    printf 'user = "%s:%s"\n' "$(json "$LOGIN" user)" "$(json "$LOGIN" password)" |
        curl -sS --fail --max-time 60 --config - "${@:2}" "https://$SITE$1"
}
