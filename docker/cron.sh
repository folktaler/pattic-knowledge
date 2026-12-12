#!/bin/sh
# Each command runs independently; a failed refresh preserves its previous data.
while true; do
    python manage.py export_data --max-age 86400
    python manage.py update_exchange_rates
    sleep 43200
done
