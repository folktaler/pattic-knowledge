#!/usr/bin/env bash
# Loads a database dump from the mini into the test site. Run it on the mini, once, after the first deploy.sh.
#   load-data.sh --dry-run   print every step, change nothing and contact nothing
#   load-data.sh             refuses when the site already holds records
#   load-data.sh --force     replaces everything the site holds, after a backup
# PATTIC_DUMP names another dump file.
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
FORCE=
for option in "$@"; do
    case $option in
        --dry-run) DRY=1 ;;
        --force) FORCE=1 ;;
        *) stop "usage: load-data.sh [--dry-run] [--force]" ;;
    esac
done
DUMP=${PATTIC_DUMP:-$HOME/pattic/data/pattic-local-2026-12-27-f-after-icai.dump}
COUNT="cd $DIR
docker compose exec -T pattic-knowledge-db psql -U pattic -d pattic -Atc 'select count(*) from pattic_knowledgeitem'"

step "1. The dump is there, and the site holds no records"
[ -s "$DUMP" ] || stop "No dump at $DUMP"
if [ "$DRY" ]; then box "$COUNT"
else
    records=$(box "$COUNT")
    case $records in
        '' | *[!0-9]*) stop "The box did not say how many records it holds. Run deploy.sh first." ;;
        0) ;;
        *)
            [ "$FORCE" ] || stop "The site already holds $records records. Nothing was changed. --force replaces them, with every edit and every account."
            echo "Replacing $records records (--force)"
            ;;
    esac
fi

step "2. Back up what the site holds now"
box "umask 077
cd $DIR
docker compose exec -T pattic-knowledge-db pg_dump -Fc -U pattic pattic >backups/before-load-$STAMP.dump
echo $DIR/backups/before-load-$STAMP.dump"

step "3. Copy the dump into the database container"
run scp -q "$DUMP" "$BOX:$DIR/load.dump"
box "cd $DIR
docker compose cp load.dump pattic-knowledge-db:/tmp/load.dump
rm load.dump
docker compose exec -T pattic-knowledge-db pg_restore --no-owner --no-privileges -f /tmp/load.sql /tmp/load.dump"

step "4. Replace the database in one transaction, with the site stopped"
# If any statement fails, the whole replacement is undone and the site starts again with what it had. Cached pages and
# PDFs name the machine they were made on.
box "cd $DIR
trap 'docker compose up -d --no-build --wait --wait-timeout 180' EXIT
docker compose stop pattic-knowledge
docker compose exec -T pattic-knowledge-db psql -q -o /dev/null -U pattic -d pattic -v ON_ERROR_STOP=1 -1 \\
    -c 'set client_min_messages = warning' -c 'drop schema public cascade' -c 'create schema public' -f /tmp/load.sql \\
    -c 'delete from public.django_cache' -c 'delete from public.pattic_pdf_cache' -c 'delete from public.django_session'
docker compose exec -T pattic-knowledge-db rm /tmp/load.sql /tmp/load.dump
docker compose run --rm -T pattic-knowledge sh -c 'sh docker/init.sh && python manage.py setup_pattic'
trap - EXIT
docker compose up -d --no-build --wait --wait-timeout 180"

step "5. Verify"
if [ "$DRY" ]; then
    box "$COUNT"
    echo "  https://$SITE/api/knowledge/ must list published records"
else
    echo "The site holds $(box "$COUNT") records"
    site /api/knowledge/ -o "$WORK/api"
    python3 - "$WORK/api" <<'PY'
import json, sys
total = json.load(open(sys.argv[1]))['total']
print(total, 'of them are published')
sys.exit(not total)
PY
fi
