#!/bin/sh
set -eu
python manage.py migrate --noinput
python manage.py createcachetable
python manage.py setup_catalog
# Dev: runserver serves static files straight from the app dirs and reloads
# code and templates on change. No collectstatic step needed.
if [ "${DEBUG:-false}" = "true" ]; then
    exec python manage.py runserver 0.0.0.0:8000
fi
python manage.py collectstatic --noinput
exec granian --interface wsgi grants.wsgi:application --host 0.0.0.0 --port 8000 \
    --workers 3 --blocking-threads 4 \
    --static-path-route /static --static-path-mount /app/static
