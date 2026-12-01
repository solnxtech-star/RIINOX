#!/bin/bash
set -o errexit
set -o pipefail

echo "🚀 Starting Django container..."

echo "📦 Collecting static files..."
python manage.py collectstatic --noinput || true

echo "🧭 Generating schema..."
python manage.py spectacular --color --file schema.yml || true

# Migrations belong in Render's Pre-Deploy Command (python manage.py migrate --noinput): run once
# per deploy, before any new server starts, so two servers starting together can't race and a
# failed migration stops the deploy instead of a half-started server. Once that is set, set
# RUN_MIGRATIONS_ON_START=false. Until then (default) they still run here. See docs/deploy_render.md.
if [ "${RUN_MIGRATIONS_ON_START:-true}" = "true" ]; then
    echo "🗄️ Applying migrations..."
    python manage.py migrate --noinput
else
    echo "🗄️ Migrations run in the pre-deploy step (RUN_MIGRATIONS_ON_START=false)."
fi

# Search by photo: download + verify the image model now, so the first search isn't slow.
# Never blocks startup: if it fails, the model is fetched on first use instead.
echo "🖼️ Preparing the image search model..."
python manage.py fetch_image_model || echo "Image model not ready yet; it will download on first use."

echo "🔥 Starting Gunicorn (production server)..."
# WEB_CONCURRENCY = worker processes (each loads the app and the photo-search model, ~250 MB):
# 1 on a 512 MB instance, 2-4 on 1-2 GB. --max-requests recycles workers to cap memory growth.
exec gunicorn config.asgi:application --bind 0.0.0.0:$PORT -k uvicorn_worker.UvicornWorker \
    --workers "${WEB_CONCURRENCY:-1}" --timeout "${GUNICORN_TIMEOUT:-60}" --graceful-timeout 30 \
    --keep-alive 5 --max-requests "${GUNICORN_MAX_REQUESTS:-2000}" --max-requests-jitter 200
