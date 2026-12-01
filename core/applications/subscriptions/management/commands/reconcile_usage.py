"""Recount this month's transaction usage from the Transaction table and fix the counters.

    python manage.py reconcile_usage                    # every organization
    python manage.py reconcile_usage --organization <id>
"""

from django.core.management.base import BaseCommand

from core.applications.subscriptions.services.usage import reconcile_transaction_usage


class Command(BaseCommand):
    help = "Recount monthly transaction usage from the Transaction table and correct the counters."

    def add_arguments(self, parser):
        parser.add_argument("--organization", help="Only this organization (id).")

    def handle(self, *args, **options):
        corrected = reconcile_transaction_usage(options.get("organization"))
        self.stdout.write(self.style.SUCCESS(f"Corrected {corrected} counter(s)."))
