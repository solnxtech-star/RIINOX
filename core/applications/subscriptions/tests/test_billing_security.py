"""
Billing hardening: no request-wide transaction, one payable checkout per purchase,
money on a closed checkout raises an alert instead of vanishing, raw webhook bodies
are redacted once settled, the optional webhook IP allow-list, and command throttles.
"""

from __future__ import annotations

import json

from django.core import mail
from django.core.cache import cache
from django.test import TestCase
from django.test import override_settings
from django.urls import resolve
from rest_framework.test import APIClient

from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.subscriptions.models import PaymentTransaction
from core.applications.subscriptions.models import Plan
from core.applications.subscriptions.models import PlanPrice
from core.applications.subscriptions.models import WebhookEvent
from core.applications.subscriptions.providers.base import SavedMethod
from core.applications.subscriptions.providers.registry import get_provider
from core.applications.subscriptions.services.payments import PAID_AFTER_CLOSE
from core.applications.subscriptions.signals import billing_anomaly
from core.applications.users.models import Membership
from core.applications.users.services import seed_default_roles
from core.applications.users.tests.factories import UserFactory
from core.helper.enums import PaymentTransactionStatus

BILLING_SETTINGS = {
    "BILLING_PROVIDER_BY_CURRENCY": {"*": "fake"},
    "BILLING_ALLOW_FAKE_PROVIDER": True,
    "BILLING_ALLOWED_CALLBACK_HOSTS": ["app.example.com"],
    "BILLING_WEBHOOK_PROCESS_INLINE": True,
    "BILLING_ALERT_EMAILS": ["billing-alerts@example.com"],
}
CALLBACK = "https://app.example.com/billing/done"


@override_settings(**BILLING_SETTINGS)
class BillingSecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.org = OrganizationFactory()
        roles = seed_default_roles(self.org)
        self.owner = UserFactory()
        Membership.objects.create(user=self.owner, organization=self.org, role=roles["owner"])
        self.pro = Plan.objects.create(
            code="pro", name="Pro", is_public=True, is_active=True, sort_order=10,
            max_users=20, max_products=None, max_locations=5, max_transactions_per_month=None,
        )
        PlanPrice.objects.create(plan=self.pro, currency="NGN", interval="monthly", amount_minor=1_500_000)
        PlanPrice.objects.create(plan=self.pro, currency="NGN", interval="yearly", amount_minor=15_000_000)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.base = f"/api/organizations/{self.org.pk}/billing"
        self.provider = get_provider("fake")

    def _checkout(self, **overrides):
        body = {"plan": "pro", "interval": "monthly", "callback_url": CALLBACK, **overrides}
        return self.client.post(f"{self.base}/checkout/", body, format="json")

    def _pay_and_notify(self, reference):
        # Pays with a card the provider saves, as a real checkout does (its token reaches the webhook).
        self.provider.settle(reference, saved_method=SavedMethod(
            provider="fake", token=f"tok_secret_{reference}", customer_id="cus_1",
            customer_email="owner@example.com", fingerprint="fp_1", brand="visa", last4="4242",
            exp_month=12, exp_year=2030,
        ))
        body, headers = self.provider.build_webhook(self.provider.verify_transaction(reference))
        with self.captureOnCommitCallbacks(execute=True):
            return APIClient().post(
                "/api/billing/webhooks/fake/", body, content_type="application/json",
                HTTP_X_FAKE_SIGNATURE=headers["x-fake-signature"],
            )

    # ------------------------------------------------------------ transactions
    def test_billing_endpoints_are_outside_the_request_transaction(self):
        for path in ("/api/billing/plans/", "/api/billing/webhooks/fake/", f"{self.base}/checkout/", f"{self.base}/"):
            self.assertIn("default", getattr(resolve(path).func, "_non_atomic_requests", set()), path)

    # ------------------------------------------------------- double checkouts
    def test_same_purchase_twice_without_idempotency_key_gives_one_link(self):
        first = self._checkout()
        second = self._checkout()
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(second.data["reference"], first.data["reference"])
        self.assertEqual(second.data["authorization_url"], first.data["authorization_url"])
        self.assertEqual(PaymentTransaction.objects.filter(organization=self.org).count(), 1)

    def test_a_different_choice_closes_the_older_unpaid_link(self):
        monthly = self._checkout().data["reference"]
        yearly = self._checkout(interval="yearly").data["reference"]
        self.assertNotEqual(monthly, yearly)
        old = PaymentTransaction.objects.get(reference=monthly)
        self.assertEqual(old.status, PaymentTransactionStatus.FAILED)
        self.assertEqual(old.failure_code, "superseded")
        self.assertEqual(
            PaymentTransaction.objects.filter(organization=self.org, status=PaymentTransactionStatus.PENDING).count(), 1
        )

    # ------------------------------------------------ money on a closed link
    def test_paying_a_closed_link_is_not_applied_and_alerts_once(self):
        monthly = self._checkout().data["reference"]
        self._checkout(interval="yearly")  # closes the monthly link

        alerts = []
        billing_anomaly.connect(lambda sender, **kw: alerts.append(kw), weak=False, dispatch_uid="test-alerts")
        try:
            self.assertEqual(self._pay_and_notify(monthly).status_code, 200)
            self.assertEqual(self._pay_and_notify(monthly).status_code, 200)  # redelivery
        finally:
            billing_anomaly.disconnect(dispatch_uid="test-alerts")

        payment = PaymentTransaction.objects.get(reference=monthly)
        self.assertTrue(payment.failure_code.startswith(PAID_AFTER_CLOSE))
        self.assertEqual(payment.status, PaymentTransactionStatus.FAILED)
        self.assertEqual([a["kind"] for a in alerts], [PAID_AFTER_CLOSE])
        # The plan was not granted for that money.
        self.assertTrue(self.client.get(f"{self.base}/entitlements/").data["is_free"])
        # A person is emailed.
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(monthly, mail.outbox[0].subject)
        self.assertEqual(mail.outbox[0].to, ["billing-alerts@example.com"])

    def test_paying_the_current_link_still_activates_the_plan(self):
        self._checkout()
        current = self._checkout(interval="yearly").data["reference"]
        self.assertEqual(self._pay_and_notify(current).status_code, 200)
        self.assertEqual(self.client.get(f"{self.base}/entitlements/").data["plan_code"], "pro")

    # ---------------------------------------------------- webhook retention
    def test_settled_webhook_body_is_redacted(self):
        reference = self._checkout().data["reference"]
        self._pay_and_notify(reference)
        saved = self.provider.transactions[reference].saved_method
        self.assertIsNotNone(saved, "the fake checkout should save a card, or this test proves nothing")
        event = WebhookEvent.objects.get()
        self.assertEqual(event.payload["data"]["method"]["token"], "[redacted]")
        self.assertNotIn(saved.token, json.dumps(event.payload))

    # --------------------------------------------------- webhook allow-list
    @override_settings(BILLING_WEBHOOK_ALLOWED_IPS=["52.31.139.75"])
    def test_webhook_from_an_unlisted_ip_is_refused_before_anything_is_stored(self):
        reference = self._checkout().data["reference"]
        self.provider.settle(reference)
        body, headers = self.provider.build_webhook(self.provider.verify_transaction(reference))
        refused = APIClient().post(
            "/api/billing/webhooks/fake/", body, content_type="application/json",
            HTTP_X_FAKE_SIGNATURE=headers["x-fake-signature"], REMOTE_ADDR="10.0.0.9",
        )
        self.assertEqual(refused.status_code, 403)
        self.assertFalse(WebhookEvent.objects.exists())

        with self.captureOnCommitCallbacks(execute=True):
            accepted = APIClient().post(
                "/api/billing/webhooks/fake/", body, content_type="application/json",
                HTTP_X_FAKE_SIGNATURE=headers["x-fake-signature"],
                REMOTE_ADDR="52.31.139.75", HTTP_X_FORWARDED_FOR="52.31.139.75",
            )
        self.assertEqual(accepted.status_code, 200, accepted.content)

    # -------------------------------------------------------------- throttles
    def test_billing_commands_are_rate_limited(self):
        statuses = [self.client.post(f"{self.base}/cancel/").status_code for _ in range(21)]
        self.assertNotIn(429, statuses[:20])
        self.assertEqual(statuses[20], 429)
