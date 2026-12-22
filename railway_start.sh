#!/bin/sh
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py seed_data 2>&1
.venv/bin/python manage.py wise_subscribe --url https://$RAILWAY_PUBLIC_DOMAIN/payments/webhooks/wise/  --apply 2>&1
exec .venv/bin/daphne marvin.asgi:application -b 0.0.0.0 -p ${PORT:-8080}