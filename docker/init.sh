#!/bin/sh
set -eu
# Separate from serving: run once before web starts in production.
python - <<'PY'
import os
import time

import psycopg

for attempt in range(30):
    try:
        with psycopg.connect(
            host=os.environ['POSTGRES_HOST'], port=os.getenv('POSTGRES_PORT', '5432'),
            dbname=os.environ['POSTGRES_DB'], user=os.environ['POSTGRES_USER'],
            password=os.environ['POSTGRES_PASSWORD'], connect_timeout=2,
        ):
            break
    except psycopg.OperationalError:
        if attempt == 29:
            raise
        time.sleep(2)
PY
python manage.py migrate --noinput
python manage.py createcachetable
python manage.py setup_catalog
