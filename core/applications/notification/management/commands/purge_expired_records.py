"""Apply the retention rules now: read notifications after 90 days, audit entries after 7 years.

    python manage.py purge_expired_records
"""

from django.core.management.base import BaseCommand

from core.applications.notification.retention import purge_expired_audit_logs
from core.applications.notification.retention import purge_read_notifications


class Command(BaseCommand):
    help = "Delete read notifications and audit entries past their retention period (financial records untouched)."

    def handle(self, *args, **options):
        notifications = purge_read_notifications()
        audit = purge_expired_audit_logs()
        self.stdout.write(self.style.SUCCESS(f"Deleted {notifications} read notifications and {audit} audit entries."))
