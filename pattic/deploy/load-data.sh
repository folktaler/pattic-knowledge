#!/usr/bin/env bash
# Loads a database dump from the mini into the test site. Run it on the mini, once, after the first deploy.sh.
#   load-data.sh --dry-run   print every step, change nothing and contact nothing
#   load-data.sh             refuses when the site already holds records, job listings or accounts
#   load-data.sh --force     replaces everything the site holds, after a backup, but still refuses when readers have sent suggestions or questions
#   load-data.sh --force --drop-reader-messages     replaces those too
# PATTIC_DUMP names another dump file.
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
FORCE=
DROP=
for option in "$@"; do
    case $option in
        --dry-run) DRY=1 ;;
        --force) FORCE=1 ;;
        --drop-reader-messages) DROP=1 ;;
        *) stop "usage: load-data.sh [--dry-run] [--force [--drop-reader-messages]]" ;;
    esac
done
DUMP=${PATTIC_DUMP:-$HOME/pattic/data/pattic-local-2026-12-27-f-after-icai.dump}
# Everything somebody can have made on the site needs an account, or is a record, a job listing or a message from a reader.
# An image from before the question form has no table for what it sends, and a plain count would then fail.
HOLDS="cd $DIR
docker image inspect pattic-knowledge:live >/dev/null
docker compose exec -T pattic-knowledge-db psql -U pattic -d pattic -At -F ' ' -c 'select (select count(*) from pattic_knowledgeitem),
    (select count(*) from pattic_joblisting), (select count(*) from auth_user), (select count(*) from catalog_suggestion),
    case when to_regclass(\$\$wagtailforms_formsubmission\$\$) is null then 0 else
        (xpath(\$\$/row/n/text()\$\$, query_to_xml(\$\$select count(*) as n from wagtailforms_formsubmission\$\$, false, true, \$\$\$\$)))[1]::text::int end'"

step "1. The dump is there, and the site holds no records, job listings, accounts or messages from readers"
[ -s "$DUMP" ] || stop "No dump at $DUMP"
if [ "$DRY" ]; then box "$HOLDS"
else
    held=$(box "$HOLDS")
    [[ $held =~ ^([0-9]+)\ ([0-9]+)\ ([0-9]+)\ ([0-9]+)\ ([0-9]+)$ ]] || stop "The box did not say what it holds. Run deploy.sh first."
    messages="${BASH_REMATCH[4]} suggestions and ${BASH_REMATCH[5]} form submissions from readers"
    said="${BASH_REMATCH[1]} records, ${BASH_REMATCH[2]} job listings, ${BASH_REMATCH[3]} accounts, $messages"
    if [ "$held" != '0 0 0 0 0' ]; then
        [ "${BASH_REMATCH[4]}${BASH_REMATCH[5]}" = 00 ] || [ "$FORCE$DROP" = 11 ] ||
            stop "The site holds $messages. Nothing was changed. --force alone does not replace them. --force --drop-reader-messages does: their only copy is then the backup that it makes first, $DIR/backups/before-load-<date-time>.dump on the box."
        [ "$FORCE" ] || stop "The site already holds $said. Nothing was changed. --force replaces everything, with every edit, setting and account."
        echo "Replacing $said (--force${DROP:+ --drop-reader-messages}). The backup will be $DIR/backups/before-load-$STAMP.dump on the box."
    fi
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

step "4. Load it into a second database and prepare that, while the site keeps running"
# Cached pages and PDFs name the machine they were made on.
box "cd $DIR
docker compose exec -T pattic-knowledge-db psql -q -U pattic -d postgres -v ON_ERROR_STOP=1 -c 'set client_min_messages = warning' \\
    -c 'drop database if exists pattic_new' -c 'drop database if exists pattic_old' -c 'create database pattic_new'
docker compose exec -T pattic-knowledge-db psql -q -o /dev/null -U pattic -d pattic_new -v ON_ERROR_STOP=1 -1 -f /tmp/load.sql \\
    -c 'delete from public.django_cache' -c 'delete from public.pattic_pdf_cache' -c 'delete from public.django_session'
docker compose exec -T pattic-knowledge-db rm /tmp/load.sql /tmp/load.dump
docker compose run --rm -T -e POSTGRES_DB=pattic_new pattic-knowledge sh -c 'sh docker/init.sh && python manage.py setup_pattic'"

step "5. Put it in the place of the site's database, with the site stopped"
# If the site does not start on the new data, its own database goes back and it starts on that.
box "cd $DIR
start() { docker compose up -d --no-build --wait --wait-timeout 180; }
swap() {
    docker compose exec -T pattic-knowledge-db psql -q -U pattic -d postgres -v ON_ERROR_STOP=1 -1 \\
        -c \"alter database pattic rename to \$1\" -c \"alter database \$2 rename to pattic\"
}
trap start EXIT
docker compose stop pattic-knowledge
swap pattic_old pattic_new
trap 'docker compose stop pattic-knowledge; swap pattic_new pattic_old; start' EXIT
start
trap - EXIT
docker compose exec -T pattic-knowledge-db psql -q -U pattic -d postgres -c 'drop database pattic_old'"

step "6. Verify"
if [ "$DRY" ]; then
    box "$HOLDS"
    echo "  https://$SITE/api/knowledge/ must list published records"
else
    echo "The site holds (records, job listings, accounts, suggestions, form submissions): $(box "$HOLDS")"
    site --fail -o "$WORK/api" "https://$SITE/api/knowledge/"
    python3 - "$WORK/api" <<'PY'
import json, sys
total = json.load(open(sys.argv[1]))['total']
print(total, 'of them are published')
sys.exit(not total)
PY
fi
