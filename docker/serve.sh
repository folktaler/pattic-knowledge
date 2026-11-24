#!/bin/sh
set -eu
exec granian --interface wsgi grants.wsgi:application --host 0.0.0.0 --port 8000 \
    --workers 3 --blocking-threads 4 \
    --static-path-route /static --static-path-mount /app/static
