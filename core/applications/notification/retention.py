"""
How long notifications and audit entries are kept (approved Dec 2026):

* Read notifications: NOTIFICATION_READ_RETENTION_DAYS (90) after they were read. Unread ones are
  never purged: someone still has to see them.
* Audit log: AUDIT_LOG_RETENTION_YEARS (7). The audit log refuses every update and delete
  (AuditLogQuerySet); `purge_expired_audit_logs` is the one sanctioned exception, and each purge
  is itself recorded in the audit log.
* Financial records (invoices, payments, receipts, ledgers) are NOT touched here: they follow
  their own retention rules.

Both purges delete in small batches (each its own short transaction), so they never lock a
big table or hold a long transaction. Run daily by beat (once the worker runs) or by hand:
`python manage.py purge_expired_records`.

Partitioning the audit log by month (so old months could be detached instead of deleted) needs
the month inside the table's primary key; Django 5.1 can't model a composite primary key, so it
waits for the Django 5.2 upgrade. Meanwhile a BRIN index on created_at keeps the purge cheap.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.db.models import QuerySet
from django.utils import timezone

logger = logging.getLogger("notifications")

BATCH = 5000


def purge_read_notifications(*, days: int | None = None, batch: int = BATCH, max_batches: int = 200) -> int:
    from core.applications.notification.models import Notification

    days = days if days is not None else settings.NOTIFICATION_READ_RETENTION_DAYS
    cutoff = timezone.now() - timedelta(days=days)
    expired = Notification.objects.filter(is_read=True).filter(
        Q(read_at__lt=cutoff) | Q(read_at__isnull=True, created_at__lt=cutoff)
    )
    deleted = 0
    for _ in range(max_batches):
        ids = list(expired.values_list("pk", flat=True)[:batch])
        if not ids:
            break
        with transaction.atomic():
            deleted += Notification.objects.filter(pk__in=ids).delete()[0]
    if deleted:
        logger.info("retention.notifications_purged", extra={"deleted": deleted, "days": days})
    return deleted


def purge_expired_audit_logs(*, years: int | None = None, batch: int = BATCH, max_batches: int = 200) -> int:
    """Delete audit entries older than the retention period. The only sanctioned audit deletion."""
    from core.applications.notification.audit.action import AuditAction
    from core.applications.notification.audit.services import record as audit_record
    from core.applications.notification.models import AuditLog

    years = years if years is not None else settings.AUDIT_LOG_RETENTION_YEARS
    now = timezone.now()
    try:
        cutoff = now.replace(year=now.year - years)
    except ValueError:  # 29 February
        cutoff = now.replace(year=now.year - years, day=28)
    deleted = 0
    for _ in range(max_batches):
        ids = list(AuditLog.objects.filter(created_at__lt=cutoff).values_list("pk", flat=True)[:batch])
        if not ids:
            break
        with transaction.atomic():
            # Django's own QuerySet.delete on purpose: AuditLogQuerySet.delete() refuses all
            # other deletes, so this retention purge is the only path that can remove entries.
            deleted += QuerySet.delete(AuditLog.objects.filter(pk__in=ids))[0]
    if deleted:
        with transaction.atomic():
            audit_record(
                action=AuditAction.AUDIT_LOG_RETENTION_PURGED,
                metadata={"deleted": deleted, "older_than": cutoff.isoformat(), "retention_years": years},
            )
        logger.info("retention.audit_logs_purged", extra={"deleted": deleted, "years": years})
    return deleted
