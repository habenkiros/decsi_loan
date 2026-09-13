#!/bin/sh
set -eu

mkdir -p /app/media /app/staticfiles

use_gunicorn="${USE_GUNICORN:-0}"

if [ "$use_gunicorn" = "1" ] && [ "$(id -u)" = "0" ]; then
  chown -R appuser:appuser /app/media /app/staticfiles 2>/dev/null || true
  exec gosu appuser /app/scripts/docker_entrypoint.sh
fi

if [ "$use_gunicorn" = "1" ]; then
  echo "[entrypoint] Applying migrations..."
  python manage.py migrate --noinput
  echo "[entrypoint] Collecting static files..."
  python manage.py collectstatic --noinput
  echo "[entrypoint] Starting gunicorn as $(id -un)..."
  exec gunicorn decsi_loan.wsgi:application -c gunicorn.conf.py
fi

echo "[entrypoint] DEBUG/dev runserver as $(id -un)..."
exec python manage.py runserver 0.0.0.0:8000
