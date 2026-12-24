#!/bin/sh
set -e
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py seed_data 2>&1
.venv/bin/python manage.py make_signing_cert > .env

(
  sleep 30
  .venv/bin/python manage.py wise_subscribe --url "https://$RAILWAY_PUBLIC_DOMAIN/payments/webhooks/wise/" --apply 2>&1 || echo "wise_subscribe failed"
) &
exec .venv/bin/daphne marvin.asgi:application -b 0.0.0.0 -p "${PORT:-8080}"