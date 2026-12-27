#!/usr/bin/env bash
# Switches the newsletter box on the home page of https://pattic.folktaler.com on or off. Run it on the mini. It prints no key.
#   newsletter-box.sh on    refuses unless the last deploy passed and its site holds the consent line; takes the keys out again if a check fails
#   newsletter-box.sh off   the card links to Ghost's own sign-up again
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
CONSENT='By subscribing you agree to receive PATTIC emails. You can unsubscribe at any time.'
KEYS=$HOME/_work/pattic-turnstile.json

# After a change of .env. The image stays the one that runs now, which after a failed deploy is not the live one.
RESTART="PATTIC_IMAGE=\$(docker inspect -f '{{.Config.Image}}' pattic-knowledge || true)
export PATTIC_IMAGE
docker compose up -d --no-build --wait --wait-timeout 180
docker compose exec -T pattic-knowledge python manage.py shell -v0 -c 'from django.core.cache import cache; cache.clear()'"

home() { site --fail --retry 5 --retry-delay 3 --retry-all-errors -o "$WORK/home" "https://$SITE/"; }
switch_off() {
    box "umask 077
cd $DIR
grep -v '^PATTIC_TURNSTILE_' .env >.env.new
mv .env.new .env
$RESTART" && home && ! grep -q data-newsletter= "$WORK/home"
}
# However the run ends, also with Ctrl-C or a lost session.
put_back() {
    trap '' HUP INT PIPE TERM
    if switch_off >"$WORK/back" 2>&1; then echo "The two keys are out of .env again, and the newsletter box is off." >&2
    else
        cat "$WORK/back" >&2
        echo "The newsletter box may still be ON. Run newsletter-box.sh off." >&2
    fi
}

case "$#$*" in
    1on)
        step "1. The keys are there, and the site that runs holds the consent line"
        site_key=$(json "$KEYS" site_key)
        secret=$(json "$KEYS" secret)
        [[ $site_key =~ ^[A-Za-z0-9_-]+$ && $secret =~ ^[A-Za-z0-9_-]+$ ]] || stop "The keys in $KEYS do not look like keys. Nothing was changed."
        # Else a later start without PATTIC_IMAGE, as in load-data.sh, could show the box from an image without the line.
        box "running=\$(docker inspect -f '{{.Image}}' pattic-knowledge)
live=\$(docker image inspect -f '{{.Id}}' pattic-knowledge:live)
[ \"\$running\" = \"\$live\" ]" ||
            stop "The image that runs is not the live one, so the last deploy did not pass, or the box could not be asked. Finish that deploy or roll it back first. Nothing was changed."
        box "cd $DIR
docker compose exec -T pattic-knowledge grep -qF '$CONSENT' pattic/templates/pattic/home.html" ||
            stop "The site that runs does not hold the consent line, or could not be asked. Run deploy.sh first. Nothing was changed."

        step "2. Put the keys in .env, start the site again and empty the page cache"
        # A signal is only noted, so that it cannot skip put_back. It still ends ssh and curl, and so the step.
        INTERRUPTED=
        trap 'INTERRUPTED=1' HUP INT PIPE TERM
        UNCHECKED=1
        printf 'PATTIC_TURNSTILE_SITE_KEY=%s\nPATTIC_TURNSTILE_SECRET_KEY=%s\n' "$site_key" "$secret" | box_input "umask 077
cd $DIR
{ grep -v '^PATTIC_TURNSTILE_' .env; cat; } >.env.new
mv .env.new .env
{ $RESTART
} </dev/null"

        step "3. The home page shows the box and the consent line"
        home
        grep -qF "data-newsletter=\"$site_key\"" "$WORK/home" || stop "The home page does not show the box"
        grep -qF "$CONSENT" "$WORK/home" || stop "The home page does not show the consent line"
        [ -z "$INTERRUPTED" ] || stop "Interrupted"
        UNCHECKED=
        echo "The newsletter box is on."
        ;;
    1off)
        step "Take the keys out of .env, start the site again and look at the home page"
        switch_off || stop "The newsletter box may still be ON."
        echo "The newsletter box is off."
        ;;
    *) stop "usage: newsletter-box.sh on | off" ;;
esac
