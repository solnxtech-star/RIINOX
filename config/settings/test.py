import os

os.environ.setdefault("DATABASE_URL", "sqlite:///test_db.sqlite3")
os.environ.setdefault("FRONTEND_URL", "http://localhost:3000")

from .base import *  # noqa: F403
from .base import TEMPLATES
from .base import env

CLOUDINARY_STORAGE = {
    "CLOUD_NAME": "test_cloud",
    "API_KEY": "test_key",
    "API_SECRET": "test_secret",
}

SEEDING_SKIP = ("document_templates",)

# GENERAL
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#secret-key
SECRET_KEY = env(
    "DJANGO_SECRET_KEY",
    default="CtK9CYd6nEkC2kMCVtJSXt82O7J7rX7Alzhdo50RSiQRcQ6p2TUODRpKqwzMmhWE",
)
# Fernet keys for EncryptedTextField / EncryptedJSONField (core.helper.fields).
# Test-only key; production reads its own from the environment.
FIELD_ENCRYPTION_KEYS = env.list(
    "FIELD_ENCRYPTION_KEYS", default=["gJpvFqWBpmBYnIXAru5bXaii7LqCe_UK8oxcwtnUBAQ="]
)
# https://docs.djangoproject.com/en/dev/ref/settings/#test-runner
TEST_RUNNER = "django.test.runner.DiscoverRunner"

# PASSWORDS
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#password-hashers
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# EMAIL
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#email-backend
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

# DEBUGGING FOR TEMPLATES
# ------------------------------------------------------------------------------
TEMPLATES[0]["OPTIONS"]["debug"] = True  # type: ignore[index]

# MEDIA
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#media-url
MEDIA_URL = "http://media.testserver/"
# Your stuff...
# ------------------------------------------------------------------------------

# Tests assert exact figures right after writing data.
DASHBOARD_CACHE_SECONDS = 0

# Run Celery tasks inline (no broker in tests), e.g. notification emails.
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

# Live notifications: in-process channel layer (no Redis in tests).
CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}

# Send notification emails inline so tests can assert on mail.outbox.
NOTIFICATION_EMAIL_MODE = "sync"

# Search by photo: a tiny colour-histogram stand-in, so tests never download the real model.
IMAGE_SEARCH_EMBEDDER = "core.applications.products.tests.fake_embedder.ColourHistogramEmbedder"
