"""
Startup checks for background work (shown by `manage.py check` and at every server start).
They catch a half-done switch of BACKGROUND_WORKER_ENABLED, the one setting that decides
whether a Celery worker runs the project's slow and scheduled work (core/helper/background.py).
"""

from django.conf import settings
from django.core.checks import Warning
from django.core.checks import register


@register()
def background_worker_settings(app_configs=None, **kwargs):
    enabled = getattr(settings, "BACKGROUND_WORKER_ENABLED", False)
    warnings = []
    if enabled and getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
        warnings.append(Warning(
            "BACKGROUND_WORKER_ENABLED is true but CELERY_TASK_ALWAYS_EAGER is also true, so queued jobs "
            "still run inside requests instead of on the worker.",
            hint="Remove CELERY_TASK_ALWAYS_EAGER from the environment (it follows BACKGROUND_WORKER_ENABLED).",
            id="riinox.W001",
        ))
    mode = getattr(settings, "NOTIFICATION_EMAIL_MODE", "thread")
    if enabled and mode != "celery":
        warnings.append(Warning(
            f"BACKGROUND_WORKER_ENABLED is true but NOTIFICATION_EMAIL_MODE is '{mode}', so notification emails "
            "are still sent from the web process (no retries).",
            hint="Remove NOTIFICATION_EMAIL_MODE from the environment (it follows BACKGROUND_WORKER_ENABLED).",
            id="riinox.W002",
        ))
    if not enabled and mode == "celery":
        warnings.append(Warning(
            "NOTIFICATION_EMAIL_MODE is 'celery' but BACKGROUND_WORKER_ENABLED is false: with no worker, "
            "emails are sent inside the request.",
            hint="Remove NOTIFICATION_EMAIL_MODE from the environment (it follows BACKGROUND_WORKER_ENABLED).",
            id="riinox.W003",
        ))
    if enabled and not getattr(settings, "CELERY_BROKER_URL", ""):
        warnings.append(Warning(
            "BACKGROUND_WORKER_ENABLED is true but no Celery broker (REDIS_URL) is configured.",
            hint="Set REDIS_URL to a Redis that keeps its data (not a free tier that can drop queued jobs).",
            id="riinox.W004",
        ))
    return warnings
