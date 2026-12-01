"""Retention: read notifications after 90 days, audit entries after 7 years; the audit log stays immutable otherwise."""

from __future__ import annotations

import io
from datetime import timedelta

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.inventory.tests.factories import UserFactory
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.models import AuditLog
from core.applications.notification.models import ImmutableAuditLogError
from core.applications.notification.models import Notification
from core.applications.notification.retention import purge_expired_audit_logs
from core.applications.notification.retention import purge_read_notifications


def _id(value) -> str:
    return str(value).replace("-", "")  # UUIDs come back with or without dashes


def _ids(values) -> set[str]:
    return {_id(v) for v in values}


class RetentionTests(TestCase):
    def setUp(self):
        self.org = OrganizationFactory()
        self.user = UserFactory()

    def _notification(self, *, is_read, read_days_ago=None, created_days_ago=0):
        n = Notification.objects.create(
            organization=self.org, recipient=self.user, notification_type="low_stock", title="Low", message="m",
            is_read=is_read,
            read_at=timezone.now() - timedelta(days=read_days_ago) if read_days_ago is not None else None,
        )
        Notification.objects.filter(pk=n.pk).update(created_at=timezone.now() - timedelta(days=created_days_ago))
        return n

    def test_read_notifications_are_kept_90_days_and_unread_forever(self):
        old_read = self._notification(is_read=True, read_days_ago=91, created_days_ago=120)
        recent_read = self._notification(is_read=True, read_days_ago=10, created_days_ago=120)
        old_unread = self._notification(is_read=False, created_days_ago=400)
        self.assertEqual(purge_read_notifications(), 1)
        remaining = _ids(Notification.objects.values_list("pk", flat=True))
        self.assertNotIn(_id(old_read.pk), remaining)
        self.assertIn(_id(recent_read.pk), remaining)
        self.assertIn(_id(old_unread.pk), remaining)  # someone still has to see it

    def _audit(self, years_ago):
        entry = AuditLog.objects.create(organization=self.org, action="invoice.created")
        # created_at is set by the database; move it back with a plain-SQL update (the model refuses updates).
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {AuditLog._meta.db_table} SET created_at = %s WHERE id = %s",
                [timezone.now() - timedelta(days=365 * years_ago + 2), entry.pk.hex if hasattr(entry.pk, "hex") else entry.pk],
            )
        return entry

    def test_audit_entries_are_kept_7_years_and_the_purge_is_itself_audited(self):
        old = self._audit(8)
        recent = self._audit(6)
        self.assertEqual(purge_expired_audit_logs(), 1)
        remaining = _ids(AuditLog.objects.values_list("pk", flat=True))
        self.assertNotIn(_id(old.pk), remaining)
        self.assertIn(_id(recent.pk), remaining)
        trail = AuditLog.objects.get(action=AuditAction.AUDIT_LOG_RETENTION_PURGED)
        self.assertEqual(trail.metadata["deleted"], 1)

    def test_the_audit_log_still_refuses_every_other_delete(self):
        self._audit(8)
        with self.assertRaises(ImmutableAuditLogError):
            AuditLog.objects.all().delete()
        with self.assertRaises(ImmutableAuditLogError):
            AuditLog.objects.first().delete()

    def test_command(self):
        self._notification(is_read=True, read_days_ago=200, created_days_ago=200)
        out = io.StringIO()
        call_command("purge_expired_records", stdout=out)
        self.assertIn("Deleted 1 read notifications", out.getvalue())
