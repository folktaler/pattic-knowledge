#!/usr/bin/env bash
# Loads a database dump from the mini into the test site. Run it on the mini, once, after the first deploy.sh.
# The site is down while it loads, and the output says for how long.
#   load-data.sh --dry-run   print every step, change nothing and contact nothing
#   load-data.sh             refuses when the site already holds records, job listings, accounts or messages from readers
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

step "2. Copy the dump into the database container"
run scp -q "$DUMP" "$BOX:$DIR/load.dump"
box "cd $DIR
docker compose cp load.dump pattic-knowledge-db:/tmp/load.dump
rm load.dump
docker compose exec -T pattic-knowledge-db pg_restore --no-owner --no-privileges -f /tmp/load.sql /tmp/load.dump"

step "3. Stop the site, back it up, load the dump into a second database and put that in its place"
# The site is down from before the backup until the swap, so the backup has everything that readers sent. If anything fails, the site
# starts again on its own database. All of it is one script on the box, which does that even when the connection to the mini is lost.
# Cached pages and PDFs name the machine they were made on.
# finish calls this when the script on the box did not say how it ended.
START="cd $DIR && docker compose up -d --no-build --wait"
# The script on the box has "before-load" in its command line for as long as it runs. The brackets keep the look itself from matching.
LOOK="pgrep -f '[b]efore-load' >/dev/null && echo 'The load is still running.' || echo 'No load is running.'; docker ps -a --filter name=pattic-knowledge"
put_back() {
    echo "The connection to the box ended, and the load may still be running there. Look first:
    ssh $BOX \"$LOOK\"
If it is still running, wait and look again. Start the site only when no load is running and pattic-knowledge is not up:
    ssh $BOX '$START'"
}
[ "$DRY" ] || UNCHECKED=1
# A connection that goes silent ends after a minute. Without this the script would wait on it for much longer.
ssh() { command ssh -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o ConnectTimeout=15 "$@"; }
box "cd $DIR
trap '' PIPE
SWAPPED=
psql() { docker compose exec -T pattic-knowledge-db psql -q -U pattic -v ON_ERROR_STOP=1 \"\$@\"; }
swap() { psql -d postgres -1 -c \"alter database pattic rename to \$1\" -c \"alter database \$2 rename to pattic\"; }
start() { docker compose up -d --no-build --wait --wait-timeout 180; }
back() {
    code=\$?
    trap - EXIT
    set +e
    echo 'It failed. The site goes back to the data it had.'
    if [ \"\$SWAPPED\" ]; then
        docker compose stop pattic-knowledge
        swap pattic_new pattic_old || echo 'The earlier data could not be put back. It is in the database pattic_old and in the backup.'
    fi
    if start; then echo \"The site is up again. It was down for \$SECONDS seconds.\"; else echo 'THE SITE IS STILL DOWN: it did not start. To try again, on the box: $START'; fi
    exit \$code
}
echo 'The site is down from now until the load is done.'
SECONDS=0
trap back EXIT
docker compose stop pattic-knowledge
# With -C an earlier backup is not written over: the name has the minute only.
(umask 077; set -C; docker compose exec -T pattic-knowledge-db pg_dump -Fc -U pattic pattic >backups/before-load-$STAMP.dump)
echo 'Backup: $DIR/backups/before-load-$STAMP.dump'
psql -d postgres -c 'set client_min_messages = warning' \\
    -c 'drop database if exists pattic_new' -c 'drop database if exists pattic_old' -c 'create database pattic_new'
psql -o /dev/null -d pattic_new -1 -f /tmp/load.sql \\
    -c 'delete from public.django_cache' -c 'delete from public.pattic_pdf_cache' -c 'delete from public.django_session'
docker compose exec -T pattic-knowledge-db rm /tmp/load.sql /tmp/load.dump
docker compose run --rm -T -e POSTGRES_DB=pattic_new pattic-knowledge sh -c 'sh docker/init.sh && python manage.py setup_pattic'
# Fails when nobody is connected any more, and the site then keeps its own data.
echo 'The new data is ready, and takes the place of the old now.'
swap pattic_old pattic_new
SWAPPED=1
start
trap - EXIT
echo \"The site is up again, on the new data. It was down for \$SECONDS seconds.\"
psql -d postgres -c 'drop database pattic_old' || echo 'The earlier database is still there, as pattic_old. The next load removes it.'" || {
    code=$?
    [ "$code" -gt 127 ] || UNCHECKED=  # Its own exit code. ssh has 255.
    exit "$code"
}
UNCHECKED=

step "4. Verify"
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
