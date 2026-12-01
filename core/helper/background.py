"""
One place that decides where slow work runs, driven by ONE setting:

    BACKGROUND_WORKER_ENABLED=false (default): no Celery worker. Work runs in the web process,
        right after the database transaction commits, and a failure is logged, never raised
        into the user's request.
    BACKGROUND_WORKER_ENABLED=true: a Celery worker (with beat inside it, see
        compose/production/django/celery/worker/start) runs it, with the task's own retries.

Every feature should call `run_in_background(task, ...)` instead of `task.delay(...)` or
checking settings itself, so a new feature follows the switch automatically.

Settings that follow the switch (overridable, but you shouldn't need to):
    CELERY_TASK_ALWAYS_EAGER  = not BACKGROUND_WORKER_ENABLED
    NOTIFICATION_EMAIL_MODE   = "celery" if BACKGROUND_WORKER_ENABLED else "thread"
"""

from __future__ import annotations

import logging
from typing import Any

from django.conf import settings
from django.db import transaction

logger = logging.getLogger(__name__)


def worker_enabled() -> bool:
    """True when a Celery worker is running and should take background work."""
    return bool(getattr(settings, "BACKGROUND_WORKER_ENABLED", False))


def run_in_background(task: Any, *args: Any, countdown: int | None = None, after_commit: bool = True,
                      **kwargs: Any) -> None:
    """
    Run a Celery task off the request when a worker exists; otherwise run it inline.

    * `after_commit` (default): wait until the current transaction commits, so the task sees
      the rows it needs and nothing runs for a transaction that rolled back.
    * Without a worker the task body runs once, inline (no Celery retries inside a request), and
      any error is logged instead of breaking the caller. Scheduled safety-net jobs or a manual
      re-run catch up.
    * A broker outage while queuing is logged too; it never breaks the caller.
    """
    name = getattr(task, "name", repr(task))

    def dispatch() -> None:
        if worker_enabled():
            try:
                if countdown:
                    task.apply_async(args=args, kwargs=kwargs, countdown=countdown)
                else:
                    task.apply_async(args=args, kwargs=kwargs)
            except Exception:  # noqa: BLE001 - e.g. Redis down: logged, safety nets catch up
                logger.exception("background.enqueue_failed", extra={"task": name})
            return
        try:
            task.run(*args, **kwargs) if hasattr(task, "run") else task(*args, **kwargs)
        except Exception:  # noqa: BLE001 - inline work never breaks the request that caused it
            logger.exception("background.inline_failed", extra={"task": name})

    if after_commit:
        transaction.on_commit(dispatch)
    else:
        dispatch()
