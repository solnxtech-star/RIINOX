"""Invoice background jobs, scheduled in settings.CELERY_BEAT_SCHEDULE."""

from __future__ import annotations

import logging

from celery import shared_task
from django.core.cache import cache

logger = logging.getLogger(__name__)

LOCK_KEY = "invoices:auto-reminders-lock"
LOCK_SECONDS = 60 * 60


@shared_task(name="invoices.send_automatic_reminders")
def send_automatic_reminders() -> dict[str, int]:
    """
    Email automatic payment reminders for every organisation that switched them on
    (Settings: invoice_reminders_enabled). Runs every few hours; each invoice is
    reminded at most once per interval, so repeated runs send nothing new.
    """
    if not cache.add(LOCK_KEY, "1", timeout=LOCK_SECONDS):
        return {"skipped_overlap": 1}
    try:
        return run_automatic_reminders()
    finally:
        cache.delete(LOCK_KEY)


def run_automatic_reminders() -> dict[str, int]:
    from core.applications.invoice.services.delivery import send_automatic_reminders as send_for
    from core.applications.users.models import Organization

    totals = {"sent": 0, "skipped_no_email": 0, "failed": 0, "organizations_failed": 0}
    for organization in Organization.objects.filter(is_active=True, invoice_reminders_enabled=True).iterator():
        try:
            for key, value in send_for(organization).items():
                totals[key] += value
        except Exception:  # noqa: BLE001 - next organisation
            totals["organizations_failed"] += 1
            logger.exception("invoice.auto_reminders_failed", extra={"organization_id": str(organization.pk)})
    return totals
