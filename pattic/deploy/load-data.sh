#!/usr/bin/env bash
# Loads a database dump from the mini into the test site. Run it on the mini, once, after the first deploy.sh.
# The site is down while it loads, and the output says for how long. The load itself runs on the box, apart from the connection: the mini
# only follows its log. One load runs at a time.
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
# An image from before the question form has no table for what it sends, and a plain count would then fail. After migration 0015
# setup_pattic copies those questions to a table of their own. Then both count, and a question with its original counts once.
# LOCK takes the lock, or refuses. The shell that took it and what it starts hold it until they end. The file names the log.
LOG=backups/load-$STAMP.log
PART=load.dump.$STAMP-$$.part
LOCK="cd $DIR
exec 9<>load.lock
flock -n 9 || { echo \"A load is already running. To follow it: ssh $BOX tail -n +1 -f \$(cat load.lock)\" >&2; exit 1; }"
# A connection that goes silent ends after a minute. Without this the script would wait on it for much longer.
ssh() { command ssh -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o ConnectTimeout=15 "$@"; }
COUNT="docker compose exec -T pattic-knowledge-db psql -U pattic -d pattic -At -F ' ' -c 'select (select count(*) from pattic_knowledgeitem),
    (select count(*) from pattic_joblisting), (select count(*) from auth_user), (select count(*) from catalog_suggestion),
    case when to_regclass(\$\$wagtailforms_formsubmission\$\$) is null then 0 else
        (xpath(\$\$/row/n/text()\$\$, query_to_xml(\$\$select count(*) as n from wagtailforms_formsubmission\$\$ ||
            case when to_regclass(\$\$pattic_question\$\$) is null then \$\$\$\$ else
                \$\$ full join pattic_question on original_id = wagtailforms_formsubmission.id\$\$ end, false, true, \$\$\$\$)))[1]::text::int end'"
HOLDS="$LOCK
docker image inspect pattic-knowledge:live >/dev/null
$COUNT"

step "1. The dump is there, and the site holds no records, job listings, accounts or messages from readers"
[ -s "$DUMP" ] || stop "No dump at $DUMP"
held=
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

# finish calls this when the box did not say how the load ended.
put_back() {
    echo "The box has not said how the load ended. A load that has started does not need this connection: it goes on, and ends by itself.
To see its log, which ends with LOAD: done or LOAD: failed:
    ssh $BOX tail -n +1 -f $DIR/$LOG
To see whether a load is running and the site is up:
    ssh $BOX \"flock -n $DIR/load.lock echo 'No load is running.' || echo 'A load is running.'; docker ps -a --filter name=pattic-knowledge\"
If the box or Docker restarted during the load, the site stays down. Start it only when no load is running and pattic-knowledge is not up:
    ssh $BOX '$START'"
}
# ssh itself ends with 255. A lower code is the box's own answer.
ended() { [ "$1" -gt 127 ] || UNCHECKED=; exit "$1"; }
START="cd $DIR && docker compose up -d --no-build --wait"

step "2. Copy the dump to the box"
# Under a name of this run's own and without the lock. A copy that does not arrive whole is removed. One that was left all the same, as
# when the box restarted, goes after an hour: a newer one can be on its way.
trap 'exit 130' INT  # Also when ssh ends without an error.
box "find $DIR -maxdepth 1 -name 'load.dump.*.part' -mmin +60 -delete"
UPLOAD="cd $DIR
umask 077
trap 'rm -f $PART' EXIT
cat >$PART
[ \$(stat -c %s $PART) = $(($(wc -c <"$DUMP"))) ]
trap - EXIT"
if [ "$DRY" ]; then box "$UPLOAD"
else box_input "$UPLOAD" <"$DUMP" || stop "The dump did not arrive whole. Nothing was changed."; fi

step "3. Start the load on the box and follow it. Ctrl-C ends the following only"
# The site is down from before the backup until the swap, so the backup has everything that readers sent. If anything fails, the site
# starts again on its own database. Cached pages and PDFs name the machine they were made on.
LOAD="$LOCK
umask 077
setsid bash -c \"\$(cat <<'LOAD'
set -euo pipefail
DOWN= SWAPPED=
psql() { docker compose exec -T pattic-knowledge-db psql -q -U pattic -v ON_ERROR_STOP=1 \"\$@\"; }
swap() { psql -d postgres -1 -c \"alter database pattic rename to \$1\" -c \"alter database \$2 rename to pattic\"; }
start() { docker compose up -d --no-build --wait --wait-timeout 180; }
back() {
    trap - EXIT
    set +e
    echo 'It failed. The site keeps the data it had.'
    if [ \"\$SWAPPED\" ]; then
        docker compose stop pattic-knowledge
        swap pattic_new pattic_old || echo 'The earlier data could not be put back. It is in the database pattic_old and in the backup.'
    fi
    if [ ! \"\$DOWN\" ]; then echo 'It was not stopped.'
    elif start; then echo \"The site is up again. It was down for \$SECONDS seconds.\"
    else echo 'THE SITE IS STILL DOWN: it did not start. To try again, on the box: $START'; fi
    rm -f load.dump $PART
    echo 'LOAD: failed'
    exit 1
}
trap back EXIT
echo $DIR/$LOG >load.lock
# Another load, a reader or an editor can have been here while the dump was copied.
now=\$($COUNT)
[ \"\$now\" = '$held' ] || { echo \"The site's data changed since the check. Nothing was changed.\"; exit 1; }
mv $PART load.dump
docker compose cp load.dump pattic-knowledge-db:/tmp/load.dump
rm load.dump
docker compose exec -T pattic-knowledge-db pg_restore --no-owner --no-privileges -f /tmp/load.sql /tmp/load.dump
echo 'The site is down from now until the load is done.'
SECONDS=0 DOWN=1
docker compose stop pattic-knowledge
# With -C an earlier backup is not written over: the name has the minute only.
(set -C; docker compose exec -T pattic-knowledge-db pg_dump -Fc -U pattic pattic >backups/before-load-$STAMP.dump)
echo 'Backup: $DIR/backups/before-load-$STAMP.dump'
psql -d postgres -c 'set client_min_messages = warning' \\
    -c 'drop database if exists pattic_new' -c 'drop database if exists pattic_old' -c 'create database pattic_new'
psql -o /dev/null -d pattic_new -1 -f /tmp/load.sql \\
    -c 'delete from public.django_cache' -c 'delete from public.pattic_pdf_cache' -c 'delete from public.django_session'
docker compose exec -T pattic-knowledge-db rm /tmp/load.sql /tmp/load.dump
docker compose run --rm -T -e POSTGRES_DB=pattic_new pattic-knowledge sh -c 'sh docker/init.sh && python manage.py setup_pattic'
swap pattic_old pattic_new
SWAPPED=1
start
trap - EXIT
echo \"The site is up again, on the new data. It was down for \$SECONDS seconds.\"
psql -d postgres -c 'drop database pattic_old' || echo 'The earlier database is still there, as pattic_old. The next load removes it.'
echo 'LOAD: done'
LOAD
)\" >$LOG 2>&1 </dev/null &
echo \$!"
pid=
if [ "$DRY" ]; then box "$LOAD"
else
    UNCHECKED=1
    pid=$(box "$LOAD") || ended $?
fi
run ssh -o BatchMode=yes "$BOX" "cd $DIR
tail -n +1 -f --pid=$pid $LOG
case \$(tail -n 1 $LOG) in 'LOAD: done') ;; 'LOAD: failed') exit 1 ;; *) exit 200 ;; esac" </dev/null || ended $?
trap - INT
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
