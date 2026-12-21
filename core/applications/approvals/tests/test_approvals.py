"""Approval engine: PO rules, approve/reject, dispatch to the supplier, and "ask, then complete" at the till."""

from __future__ import annotations

import uuid
from decimal import Decimal
from unittest import mock

from django.core import mail
from rest_framework.test import APIClient, APITestCase

from core.applications.approvals.models import ApprovalRequest, ApprovalStatus
from core.applications.customers.models import Customer
from core.applications.inventory.services import create_opening_stock
from core.applications.inventory.tests.factories import (
    OrganizationFactory,
    ProductFactory,
    StockLocationFactory,
    UserFactory,
)
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.models import AuditLog
from core.applications.purchase.models import Purchase, PurchaseItem
from core.applications.users.models import Membership, MembershipLocation
from core.applications.users.services import seed_default_roles
from core.applications.vendors.models import Vendor
from core.applications.warehouse.models import Warehouse


def _id(value):
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return str(value)


class ApprovalTestBase(APITestCase):
    def setUp(self):
        self.org = OrganizationFactory()
        plan = self.org.subscription.plan
        plan.max_locations = None
        plan.max_transactions_per_month = None
        plan.save(update_fields=["max_locations", "max_transactions_per_month"])
        self.roles = seed_default_roles(self.org)
        self.location = StockLocationFactory(warehouse__organization=self.org)
        self.branch = self.location.warehouse
        self.other_branch = Warehouse.objects.create(organization=self.org, name="Kano depot", code="KAN")

        self.owner = self._member("owner")
        self.buyer = self._member("inventory-manager")        # CREATE_PURCHASE + APPROVE_REQUESTS
        self.store_manager = self._member("inventory-manager")
        self.sales_manager = self._member("sales-manager")    # APPROVE_REQUESTS, no purchases
        self.rep = self._member("sales-representative")       # can sell, can't approve
        self.kano_manager = self._member("inventory-manager", branch=self.other_branch)

        self.vendor = Vendor.objects.create(organization=self.org, company_name="Dangote Cement Depot",
                                            email="orders@cement-depot.example")
        self.product = ProductFactory(organization=self.org, customer_sale_price=Decimal("15000.00"))
        self.org_url = f"/api/organizations/{uuid.UUID(str(self.org.id))}/"
        self.client = APIClient()

    def _member(self, slug, branch=None):
        user = UserFactory()
        membership = Membership.objects.create(user=user, organization=self.org, role=self.roles[slug],
                                               is_active=True, all_locations=branch is None)
        if branch is not None:
            MembershipLocation.objects.create(membership=membership, location=branch)
        return user

    def _as(self, user):
        self.client.force_authenticate(user)
        return self.client

    def _rule(self, threshold="100000.00", roles=(), active=True, user=None):
        return self._as(user or self.owner).put(f"{self.org_url}approval-rules/purchase_order/", {
            "is_active": active, "threshold": threshold, "approver_role_ids": [str(r.pk) for r in roles],
        }, format="json")

    def _po(self, quantity=100, cost="2000.00"):  # 100 bags x ₦2,000 = ₦200,000
        purchase = Purchase.objects.create(organization=self.org, vendor=self.vendor, warehouse=self.branch,
                                           ordered_by=self.buyer)
        PurchaseItem.objects.create(purchase=purchase, product=self.product, quantity_ordered=quantity,
                                    purchase_cost=Decimal(cost))
        return purchase

    def _po_url(self, purchase):
        return f"{self.org_url}purchases/{purchase.pk}/"

    def _submit(self, purchase, user=None):
        return self._as(user or self.buyer).post(f"{self._po_url(purchase)}submit-for-approval/",
                                                  {"note": "Site at Lekki needs cement"}, format="json")

    def _decide(self, request_id, verb, user, **body):
        return self._as(user).post(f"{self.org_url}approvals/{request_id}/{verb}/", body, format="json")


class ApprovalRuleTests(ApprovalTestBase):
    def test_rule_starts_off_and_can_be_saved(self):
        rules = self._as(self.owner).get(f"{self.org_url}approval-rules/").json()
        self.assertEqual([(r["action"], r["is_active"]) for r in rules], [("purchase_order", False)])

        response = self._rule(roles=[self.roles["inventory-manager"]])
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual((body["is_active"], body["threshold"]), (True, "100000.00"))
        self.assertEqual([r["name"] for r in body["approver_roles"]], [self.roles["inventory-manager"].name])
        self.assertTrue(AuditLog.objects.filter(action=AuditAction.APPROVAL_RULE_UPDATED).exists())

    def test_only_settings_editors_change_rules(self):
        self.assertEqual(self._rule(user=self.rep).status_code, 403)
        unknown = self._as(self.owner).put(f"{self.org_url}approval-rules/sale/", {
            "is_active": True, "threshold": "0"}, format="json")
        self.assertEqual(unknown.status_code, 404)


class PurchaseApprovalTests(ApprovalTestBase):
    def setUp(self):
        super().setUp()
        self._rule()
        self.purchase = self._po()

    def test_po_over_threshold_cant_be_sent_ordered_or_received_before_approval(self):
        url = self._po_url(self.purchase)
        send = self._as(self.buyer).post(f"{url}send/", {"via": "whatsapp"}, format="json")
        self.assertEqual(send.status_code, 409, send.content)
        self.assertEqual(send.json()["code"], "PURCHASE_APPROVAL_REQUIRED")
        ordered = self._as(self.buyer).patch(url, {"status": "ordered"}, format="json")
        self.assertEqual(ordered.status_code, 409, ordered.content)
        item = self.purchase.items.get()
        received = self._as(self.buyer).post(f"{url}receive/", {"items_received": [
            {"item_id": str(item.pk), "quantity_received": 10}]}, format="json")
        self.assertEqual(received.status_code, 409, received.content)

        detail = self._as(self.buyer).get(url).json()
        self.assertTrue(detail["approval_required"])
        self.assertEqual(detail["approval_status"], "none")
        self.assertIn("submit_for_approval", detail["available_actions"])
        self.assertNotIn("send_to_supplier", detail["available_actions"])

    def test_po_under_threshold_goes_straight_out(self):
        small = self._po(quantity=10)  # ₦20,000
        response = self._as(self.buyer).post(f"{self._po_url(small)}send/", {"via": "whatsapp"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual((body["status"], body["sent_via"]), ("ordered", "whatsapp"))
        self.assertFalse(body["approval_required"])
        self.assertEqual(self._submit(small).status_code, 400)  # nothing to approve

    def test_submit_approve_then_email_to_supplier(self):
        response = self._submit(self.purchase)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["approval_status"], "pending")
        self.assertEqual(self._submit(self.purchase).status_code, 409)  # already waiting

        pending = self._as(self.store_manager).get(f"{self.org_url}approvals/?status=pending").json()
        rows = pending["results"] if isinstance(pending, dict) else pending
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["purchase"]["purchase_number"], self.purchase.purchase_number)
        self.assertEqual(_id(row["branch"]["id"]), _id(self.branch.pk))
        self.assertEqual(row["amount"], "200000.00")
        self.assertEqual(row["allowed_actions"], ["approve", "reject"])

        # The person who asked can't approve it, even holding APPROVE_REQUESTS.
        own = self._decide(row["id"], "approve", self.buyer)
        self.assertEqual(own.status_code, 403, own.content)
        self.assertEqual(own.json()["code"], "CANNOT_DECIDE_OWN_REQUEST")

        approved = self._decide(row["id"], "approve", self.store_manager, note="Go ahead")
        self.assertEqual(approved.status_code, 200, approved.content)
        self.assertEqual(_id(approved.json()["reviewer"]["id"]), _id(self.store_manager.pk))
        self.assertIsNotNone(approved.json()["decided_at"])
        self.assertEqual(self._decide(row["id"], "reject", self.owner, reason="x").status_code, 409)

        sent = self._as(self.buyer).post(f"{self._po_url(self.purchase)}send/", {"via": "email"}, format="json")
        self.assertEqual(sent.status_code, 200, sent.content)
        body = sent.json()
        self.assertEqual((body["status"], body["approval_status"]), ("ordered", "approved"))
        self.assertEqual(body["sent_to"], "orders@cement-depot.example")
        self.assertEqual(_id(body["approval_request"]["reviewer"]["id"]), _id(self.store_manager.pk))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].attachments[0][2], "application/pdf")
        self.assertTrue(mail.outbox[0].attachments[0][1].startswith(b"%PDF"))

        answer = self._as(self.buyer).post(f"{self._po_url(self.purchase)}supplier-response/",
                                           {"response": "accepted"}, format="json")
        self.assertEqual(answer.status_code, 200, answer.content)
        self.assertEqual(answer.json()["supplier_response"], "accepted")

    def test_failed_email_keeps_the_approval_and_the_po_unsent(self):
        request_id = self._submit(self.purchase).json()["approval_request"]["id"]
        self._decide(request_id, "approve", self.store_manager)
        with mock.patch("core.applications.purchase.dispatch._email", side_effect=OSError("SMTP down")):
            failed = self._as(self.buyer).post(f"{self._po_url(self.purchase)}send/", {"via": "email"},
                                               format="json")
        self.assertEqual(failed.status_code, 502, failed.content)
        self.purchase.refresh_from_db()
        self.assertEqual((self.purchase.status, self.purchase.approval_status), ("draft", "approved"))
        self.assertIsNone(self.purchase.sent_at)

    def test_reject_needs_a_reason_and_po_can_go_again(self):
        request_id = self._submit(self.purchase).json()["approval_request"]["id"]
        self.assertEqual(self._decide(request_id, "reject", self.store_manager).status_code, 400)
        rejected = self._decide(request_id, "reject", self.store_manager, reason="Order 60 bags, not 100")
        self.assertEqual(rejected.status_code, 200, rejected.content)
        self.assertEqual(rejected.json()["rejection_reason"], "Order 60 bags, not 100")
        detail = self._as(self.buyer).get(self._po_url(self.purchase)).json()
        self.assertEqual(detail["approval_status"], "rejected")
        self.assertIn("submit_for_approval", detail["available_actions"])
        self.assertEqual(self._submit(self.purchase).status_code, 200)

    def test_raising_the_total_withdraws_or_outgrows_approval(self):
        request_id = self._submit(self.purchase).json()["approval_request"]["id"]
        url = self._po_url(self.purchase)
        bigger = [{"product": str(self.product.pk), "quantity_ordered": 150, "purchase_cost": "2000.00"}]
        self.assertEqual(self._as(self.buyer).patch(url, {"items": bigger}, format="json").status_code, 200)
        self.assertEqual(ApprovalRequest.objects.get(pk=request_id).status, ApprovalStatus.CANCELLED)

        request_id = self._submit(self.purchase).json()["approval_request"]["id"]
        self._decide(request_id, "approve", self.store_manager)
        even_bigger = [{"product": str(self.product.pk), "quantity_ordered": 200, "purchase_cost": "2000.00"}]
        self.assertEqual(self._as(self.buyer).patch(url, {"items": even_bigger}, format="json").status_code, 200)
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.approval_status, "none")

    def test_rule_roles_and_branches_decide_who_approves(self):
        self._rule(roles=[self.roles["administrator"]])  # only administrators (and the Owner)
        request_id = self._submit(self.purchase).json()["approval_request"]["id"]
        self.assertEqual(self._decide(request_id, "approve", self.store_manager).status_code, 403)
        self.assertEqual(self._decide(request_id, "approve", self.owner).status_code, 200)

        self._rule(roles=[])
        other = self._po()
        other_id = self._submit(other).json()["approval_request"]["id"]
        # Works at another branch: can't see or decide it.
        self.assertEqual(self._decide(other_id, "approve", self.kano_manager).status_code, 404)

    def test_owner_may_approve_their_own(self):
        response = self._submit(self.purchase, user=self.owner)
        request_id = response.json()["approval_request"]["id"]
        self.assertEqual(self._decide(request_id, "approve", self.owner).status_code, 200)

    def test_requester_withdraws_and_cancelling_the_po_withdraws(self):
        request_id = self._submit(self.purchase).json()["approval_request"]["id"]
        self.assertEqual(self._decide(request_id, "cancel", self.store_manager).status_code, 403)
        self.assertEqual(self._decide(request_id, "cancel", self.buyer).status_code, 200)
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.approval_status, "none")

        request_id = self._submit(self.purchase).json()["approval_request"]["id"]
        self._as(self.buyer).post(f"{self._po_url(self.purchase)}cancel/", {"reason": "Supplier closed"},
                                  format="json")
        self.assertEqual(ApprovalRequest.objects.get(pk=request_id).status, ApprovalStatus.CANCELLED)

    def test_po_pdf(self):
        response = self._as(self.buyer).get(f"{self._po_url(self.purchase)}pdf/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))


class AskFirstCreditTests(ApprovalTestBase):
    def setUp(self):
        super().setUp()
        create_opening_stock(self.product, None, None, self.branch, 100, self.owner)
        self.customer = Customer.objects.create(organization=self.org, name="Emeka Hardware",
                                                credit_limit=Decimal("10000.00"))

    def _sell(self, user, **extra):  # 2 x ₦15,000 on credit
        return self._as(user).post(f"{self.org_url}sales/", {
            "customer": str(self.customer.pk), "location": str(self.location.pk),
            "items": [{"product": str(self.product.pk), "quantity": 2}], **extra,
        }, format="json")

    def _ask(self, user, amount="30000.00", customer=None):
        return self._as(user).post(f"{self.org_url}approvals/", {
            "action": "invoice.credit_override", "amount": amount, "warehouse_id": str(self.branch.pk),
            "customer_id": str((customer or self.customer).pk), "note": "Regular customer, pays monthly",
        }, format="json")

    def test_ask_approve_then_complete_the_sale_once(self):
        self.assertEqual(self._sell(self.rep).status_code, 409)  # over the limit

        asked = self._ask(self.rep)
        self.assertEqual(asked.status_code, 201, asked.content)
        approval_id = asked.json()["id"]
        self.assertEqual(asked.json()["allowed_actions"], ["cancel"])
        self.assertEqual(self._decide(approval_id, "approve", self.rep).status_code, 403)
        approved = self._decide(approval_id, "approve", self.sales_manager)
        self.assertEqual(approved.status_code, 200, approved.content)
        self.assertIsNotNone(approved.json()["expires_at"])

        # Someone else can't use the rep's approval.
        other = self._sell(self.sales_manager, credit_approval_id=approval_id)
        self.assertEqual(other.status_code, 201, other.content)  # holds APPROVE_REQUESTS: doesn't need it
        self.assertEqual(ApprovalRequest.objects.get(pk=approval_id).status, ApprovalStatus.APPROVED)

        sold = self._sell(self.rep, credit_approval_id=approval_id)
        self.assertEqual(sold.status_code, 201, sold.content)
        self.assertEqual(ApprovalRequest.objects.get(pk=approval_id).status, ApprovalStatus.USED)

        again = self._sell(self.rep, credit_approval_id=approval_id)
        self.assertEqual(again.status_code, 409, again.content)
        self.assertIn("used", again.json()["context"]["approval_error"])

    def test_approval_covers_only_its_amount_and_customer(self):
        approval_id = self._ask(self.rep, amount="20000.00").json()["id"]
        self._decide(approval_id, "approve", self.sales_manager)
        too_much = self._sell(self.rep, credit_approval_id=approval_id)
        self.assertEqual(too_much.status_code, 409)
        self.assertIn("covers up to", too_much.json()["context"]["approval_error"])
        # Nothing was used by the failed sale.
        self.assertEqual(ApprovalRequest.objects.get(pk=approval_id).status, ApprovalStatus.APPROVED)

    def test_reps_see_only_their_own_requests(self):
        self._ask(self.rep)
        self._ask(self.owner)
        mine = self._as(self.rep).get(f"{self.org_url}approvals/").json()
        rows = mine["results"] if isinstance(mine, dict) else mine
        self.assertEqual(len(rows), 1)
        everyone = self._as(self.sales_manager).get(f"{self.org_url}approvals/").json()
        rows = everyone["results"] if isinstance(everyone, dict) else everyone
        self.assertEqual(len(rows), 2)

    def test_purchase_orders_are_not_asked_here(self):
        response = self._as(self.rep).post(f"{self.org_url}approvals/", {
            "action": "purchase_order", "amount": "100", "warehouse_id": str(self.branch.pk)}, format="json")
        self.assertEqual(response.status_code, 400)
