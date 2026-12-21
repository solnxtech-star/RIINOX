"""Batch 7: alerts for approval requests (POs, credit, discounts) and reversed customer payments."""

from __future__ import annotations

from django.core.cache import cache

from core.applications.approvals.tests.test_approvals import ApprovalTestBase
from core.applications.notification import events as ev
from core.applications.notification.models import Notification
from core.applications.payment.tests.test_payments_api import PaymentAPITestBase
from core.applications.users.models import Membership, Role
from core.applications.users.tests.factories import UserFactory


def _recipients(event, **filters):
    return set(Notification.objects.filter(notification_type=event, **filters).values_list("recipient_id", flat=True))


class ApprovalAlertTests(ApprovalTestBase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self._rule(threshold="100000.00")

    def _submit_po(self, purchase=None):
        with self.captureOnCommitCallbacks(execute=True):
            response = self._submit(purchase or self._po())
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["approval_request"]["id"]

    def test_po_request_goes_to_people_who_may_approve_it_at_that_branch(self):
        self._submit_po()
        told = _recipients(ev.PENDING_APPROVAL)
        # Owner, and APPROVE_REQUESTS holders with access to the branch; not the buyer who asked.
        self.assertIn(self.owner.pk, told)
        self.assertIn(self.store_manager.pk, told)
        self.assertIn(self.sales_manager.pk, told)
        self.assertNotIn(self.buyer.pk, told)
        self.assertNotIn(self.rep.pk, told)
        self.assertNotIn(self.kano_manager.pk, told)  # works at another branch
        note = Notification.objects.get(notification_type=ev.PENDING_APPROVAL, recipient=self.owner)
        self.assertIn("purchase order", note.message)
        self.assertEqual(note.link["resource"], "approvals")

    def test_rule_roles_decide_who_is_told(self):
        accountant = self._member("accountant")
        self._rule(threshold="100000.00", roles=[self.roles["accountant"]])
        self._submit_po()
        self.assertEqual(_recipients(ev.PENDING_APPROVAL), {self.owner.pk, accountant.pk})

    def test_requests_group_and_the_requester_hears_the_decision(self):
        first = self._submit_po()
        self._submit_po()
        group = Notification.objects.get(notification_type=ev.PENDING_APPROVAL, recipient=self.owner)
        self.assertEqual(group.data["count"], 2)

        with self.captureOnCommitCallbacks(execute=True):
            response = self._decide(first, "reject", self.owner, reason="Too much cement for one site")
        self.assertEqual(response.status_code, 200, response.content)
        decision = Notification.objects.get(notification_type=ev.APPROVAL_DECISION, recipient=self.buyer)
        self.assertIn("rejected", decision.message)
        self.assertIn("Too much cement", decision.message)

    def test_withdrawal_tells_the_approvers_without_counting_as_waiting(self):
        request_id = self._submit_po()
        Notification.objects.all().update(is_read=True)
        with self.captureOnCommitCallbacks(execute=True):
            response = self._as(self.buyer).post(f"{self.org_url}approvals/{request_id}/cancel/", {}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        withdrawn = Notification.objects.get(notification_type=ev.PENDING_APPROVAL, recipient=self.owner,
                                             is_read=False)
        self.assertIn("withdrawn", withdrawn.message)
        self.assertEqual(withdrawn.group_key, "")

    def test_till_ask_is_announced_and_approval_reaches_the_cashier(self):
        from core.applications.customers.models import Customer

        customer = Customer.objects.create(organization=self.org, name="Emeka Hardware")
        with self.captureOnCommitCallbacks(execute=True):
            asked = self._as(self.rep).post(f"{self.org_url}approvals/", {
                "action": "invoice.credit_override", "amount": "30000.00", "warehouse_id": str(self.branch.pk),
                "customer_id": str(customer.pk)}, format="json")
        self.assertEqual(asked.status_code, 201, asked.content)
        self.assertIn(self.sales_manager.pk, _recipients(ev.PENDING_APPROVAL))
        self.assertIn("Emeka Hardware", Notification.objects.filter(
            notification_type=ev.PENDING_APPROVAL).first().data.get("latest_message", "")
            or Notification.objects.filter(notification_type=ev.PENDING_APPROVAL).first().message)

        with self.captureOnCommitCallbacks(execute=True):
            self._decide(asked.json()["id"], "approve", self.sales_manager)
        decision = Notification.objects.get(notification_type=ev.APPROVAL_DECISION, recipient=self.rep)
        self.assertIn("approved", decision.message)
        self.assertIn("24 hours", decision.message)


class PaymentReversedAlertTests(PaymentAPITestBase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.manager = UserFactory()
        Membership.objects.create(user=self.manager, organization=self.org,
                                  role=Role.objects.get(organization=self.org, slug="manager"))

    def test_reversal_is_reported_as_a_failed_transaction(self):
        receipt_id = self._pay(amount="20000.00").json()["id"]
        with self.captureOnCommitCallbacks(execute=True):
            response = self._as(self.owner).post(f"{self.url}{receipt_id}/reverse/",
                                                 {"reason": "Transfer never landed"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        told = _recipients(ev.FAILED_TRANSACTION)
        self.assertIn(self.manager.pk, told)
        self.assertIn(self.accountant.pk, told)
        self.assertNotIn(self.owner.pk, told)  # did it
        note = Notification.objects.get(notification_type=ev.FAILED_TRANSACTION, recipient=self.manager)
        self.assertIn("₦20,000", note.message)
        self.assertIn("Transfer never landed", note.message)

    def test_manager_role_can_manage_categories(self):
        manager_role = Role.objects.get(organization=self.org, slug="manager")
        self.assertTrue(manager_role.permissions.filter(code="MANAGE_CATEGORIES").exists())

    def test_settings_report_failed_transaction_as_sent(self):
        from core.applications.notification.events import EVENTS

        self.assertTrue(EVENTS[ev.FAILED_TRANSACTION].triggered)
        self.assertFalse(EVENTS[ev.INCOMING_SALES_ORDER].triggered)
