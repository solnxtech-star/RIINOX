"""Monthly transaction usage: counted after commit, soft limit, and reconciliation from the Transaction table."""

from __future__ import annotations

import io

from django.core.management import call_command
from django.db import transaction
from django.test import TestCase

from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.subscriptions.services.usage import consume_transaction_usage
from core.applications.subscriptions.services.usage import get_usage
from core.applications.subscriptions.services.usage import reconcile_transaction_usage
from core.applications.subscriptions.services.usage import set_usage
from core.applications.transactions.models import Transaction
from core.applications.transactions.services import TransactionData
from core.applications.transactions.services import create_transaction
from core.helper.custom_exceptions import BusinessRuleError
from core.helper.enums import TransactionStatusChoices
from core.helper.enums import TransactionTypeChoices
from core.helper.enums import UsageMetric

T = UsageMetric.TRANSACTIONS


class TransactionUsageTests(TestCase):
    def setUp(self):
        self.org = OrganizationFactory()
        self.plan = self.org.subscription.plan
        self.n = 0

    def _limit(self, value):
        self.plan.max_transactions_per_month = value
        self.plan.save(update_fields=["max_transactions_per_month"])

    def _sale(self):
        self.n += 1
        return create_transaction(TransactionData(
            transaction_id=f"T-{self.n}", organization=self.org, transaction_type=TransactionTypeChoices.SALE,
            status=TransactionStatusChoices.COMPLETED, content_type=None, object_id=None,
        ))

    def test_counted_after_commit(self):
        self._limit(None)
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self._sale()
        self.assertEqual(get_usage(self.org, T), 0)  # nothing held or written during the request
        for callback in callbacks:
            callback()
        self.assertEqual(get_usage(self.org, T), 1)

    def test_a_rolled_back_sale_is_not_counted(self):
        self._limit(None)
        with self.captureOnCommitCallbacks(execute=True):
            try:
                with transaction.atomic():
                    self._sale()
                    raise RuntimeError("payment failed")
            except RuntimeError:
                pass
        self.assertEqual(get_usage(self.org, T), 0)

    def test_limit_is_still_enforced(self):
        self._limit(2)
        with self.captureOnCommitCallbacks(execute=True):
            self._sale()
            self._sale()
        with self.assertRaises(BusinessRuleError) as caught, transaction.atomic():
            self._sale()
        self.assertEqual(caught.exception.code, "PLAN_LIMIT_REACHED")
        self.assertEqual(Transaction.objects.filter(organization=self.org).count(), 2)  # the refused one is undone

    def test_reconciliation_recounts_from_the_transactions(self):
        self._limit(None)
        with self.captureOnCommitCallbacks(execute=True):
            for _ in range(3):
                self._sale()
        set_usage(self.org, T, 1)  # drift, e.g. a server died before two increments
        self.assertEqual(reconcile_transaction_usage(self.org), 1)
        self.assertEqual(get_usage(self.org, T), 3)
        self.assertEqual(reconcile_transaction_usage(self.org), 0)  # already right

        set_usage(self.org, T, 99)
        call_command("reconcile_usage", stdout=io.StringIO())
        self.assertEqual(get_usage(self.org, T), 3)

    def test_soft_limit_only_reads_the_counter(self):
        self._limit(5)
        consume_transaction_usage(self.org)  # loads the plan once (then cached)
        with self.assertNumQueries(1):  # one SELECT of the counter; no UPDATE / lock during the request
            consume_transaction_usage(self.org)
