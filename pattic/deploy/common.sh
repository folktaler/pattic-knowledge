# Shared by deploy.sh, load-data.sh and newsletter-box.sh.
# shellcheck shell=bash disable=SC2034
SITE=pattic.folktaler.com
BOX_IP=178.105.172.243
BOX=root@$BOX_IP
DIR=/opt/pattic-knowledge
STAMP=$(date +%Y%m%d-%H%M)
DRY=
STEP=
UNCHECKED=  # Set while a change has not passed its checks: the script's own put_back then undoes it. In deploy.sh it names the Caddy file to put back.
WORK=$(mktemp -d)

finish() {
    local code=$?
    trap - EXIT
    if [ "$UNCHECKED" ]; then
        put_back || true
        [ "$code" != 0 ] || code=1
    fi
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

has_password() { grep -q basic_auth "${BASH_SOURCE[0]%/*}/pattic-knowledge.caddy"; }
# curl for the site. It signs in once pattic-knowledge.caddy asks for a password. The login goes in through stdin, and so never
# shows in a process list.
site() {
    local login='' file=$HOME/_work/pattic-test-site.json
    if has_password; then
        login="user = \"$(json "$file" user):$(json "$file" password)\""
    fi
    printf '%s\n' "$login" | curl -sS --max-time 60 --config - "$@"
}
