#!/bin/bash
set -o errexit
set -o pipefail

echo "🚀 Starting Django container..."

echo "📦 Collecting static files..."
python manage.py collectstatic --noinput || true

echo "🧭 Generating schema..."
python manage.py spectacular --color --file schema.yml || true

echo "🗄️ Applying migrations..."
python manage.py migrate --noinput

# Search by photo: download + verify the image model now, so the first search isn't slow.
# Never blocks startup: if it fails, the model is fetched on first use instead.
echo "🖼️ Preparing the image search model..."
python manage.py fetch_image_model || echo "Image model not ready yet; it will download on first use."

echo "🔥 Starting Gunicorn (production server)..."
exec gunicorn config.asgi:application --bind 0.0.0.0:$PORT -k uvicorn.workers.UvicornWorker
