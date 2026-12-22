#!/bin/sh
python manage.py migrate --noinput
python manage.py seed_data 2>&1
python manage.py wise_subscribe --url https://$RAILWAY_PUBLIC_DOMAIN/payments/webhooks/wise/  --apply 2>&1
exec daphne marvin.asgi:application -b 0.0.0.0 -p ${PORT:-8080}