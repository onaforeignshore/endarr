#!/bin/sh
set -e

# Run database migrations
echo "Running database migrations..."
alembic upgrade head

# Start Gunicorn
echo "Starting Endarr..."
if [ -n "$ENDARR_TLS_CERT" ] && [ -n "$ENDARR_TLS_KEY" ]; then
    echo "TLS enabled via ENDARR_TLS_CERT/ENDARR_TLS_KEY"
    exec gunicorn -b 0.0.0.0:7070 --workers 1 --timeout 30 \
        --certfile "$ENDARR_TLS_CERT" --keyfile "$ENDARR_TLS_KEY" app:app
elif [ -n "$ENDARR_TLS_CERT" ] || [ -n "$ENDARR_TLS_KEY" ]; then
    echo "ERROR: TLS requires BOTH ENDARR_TLS_CERT and ENDARR_TLS_KEY; only one is set. Starting WITHOUT TLS." >&2
    exec gunicorn -b 0.0.0.0:7070 --workers 1 --timeout 30 app:app
else
    exec gunicorn -b 0.0.0.0:7070 --workers 1 --timeout 30 app:app
fi
