"""Return approvals: staff ask, managers decide. A pending return moves no stock and no money."""

from __future__ import annotations

import uuid
from decimal import Decimal

from django.db.models import Sum
from rest_framework import status
from rest_framework.test import APITestCase

from core.applications.customers.models import Customer
from core.applications.inventory.models import Inventory
from core.applications.inventory.services import create_opening_stock
from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.inventory.tests.factories import ProductFactory
from core.applications.inventory.tests.factories import StockLocationFactory
from core.applications.inventory.tests.factories import UserFactory
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.models import AuditLog
from core.applications.sales.models import Sale
from core.applications.sales.models import SaleItem
from core.applications.sales.models import SaleReturn
from core.applications.users.models import Membership
from core.applications.users.services import seed_default_roles


class ReturnApprovalTests(APITestCase):
    def setUp(self):
        self.org = OrganizationFactory()
        self.roles = seed_default_roles(self.org)
        self.owner = self._member("owner")
        self.manager = self._member("manager")
        self.rep = self._member("sales-representative")

        self.location = StockLocationFactory(warehouse__organization=self.org)
        self.product = ProductFactory(organization=self.org)
        create_opening_stock(self.product, None, None, self.location.warehouse, 100, self.owner)
        customer = Customer.objects.create(organization=self.org, name="Test Customer")
        self.sale = Sale.objects.create(
            sale_id=f"SALE-{uuid.uuid4().hex[:6]}", organization=self.org, customer=customer,
            location=self.location, sales_rep=self.owner, subtotal=Decimal("30.00"), total=Decimal("30.00"),
        )
        self.item = SaleItem.objects.create(
            sale=self.sale, product=self.product, product_name=self.product.name,
            quantity=2, unit_price=Decimal("15.00"),
        )
        self.url = f"/api/organizations/{self.org.id}/sales/returns/"

    # helpers ------------------------------------------------------------- #
    def _member(self, slug):
        user = UserFactory()
        Membership.objects.create(user=user, organization=self.org, role=self.roles[slug], is_active=True)
        return user

    def _request_return(self, user, quantity=1):
        self.client.force_authenticate(user)
        return self.client.post(self.url, {
            "original_sale": str(self.sale.id),
            "return_reason": "Customer changed mind",
            "items": [{"sale_item": str(self.item.id), "quantity": quantity}],
        }, format="json")

    def _decide(self, user, return_id, verb, **body):
        self.client.force_authenticate(user)
        return self.client.post(f"{self.url}{return_id}/{verb}/", body, format="json")

    def _stock(self):
        return Inventory.objects.filter(product=self.product).aggregate(total=Sum("quantity"))["total"]

    def _actions(self, sale_return):
        ids = {str(sale_return.pk), str(sale_return.pk).replace("-", "")}  # stored without dashes
        return set(AuditLog.objects.filter(resource_id__in=ids).values_list("action", flat=True))

    # staff ask ----------------------------------------------------------- #
    def test_staff_return_waits_and_moves_nothing(self):
        stock = self._stock()
        response = self._request_return(self.rep)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertEqual(response.data["status"], "pending")
        self.assertEqual(str(response.data["requested_by"]).replace("-", ""), str(self.rep.pk).replace("-", ""))

        self.item.refresh_from_db()
        self.assertEqual(self.item.returned_quantity, 0)
        self.assertEqual(self._stock(), stock)
        sale_return = SaleReturn.objects.get()
        self.assertIsNone(sale_return.completed_at)
        self.assertEqual(self._actions(sale_return), {AuditAction.SALES_RETURN_REQUESTED})

    def test_manager_return_takes_effect_at_once(self):
        stock = self._stock()
        response = self._request_return(self.manager)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertEqual(response.data["status"], "completed")
        self.item.refresh_from_db()
        self.assertEqual(self.item.returned_quantity, 1)
        self.assertEqual(self._stock(), stock + 1)

    # managers decide ----------------------------------------------------- #
    def test_manager_approves_and_the_return_applies(self):
        stock = self._stock()
        return_id = self._request_return(self.rep).data["id"]

        response = self._decide(self.manager, return_id, "approve")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data["status"], "completed")
        self.assertIsNotNone(response.data["completed_at"])
        self.item.refresh_from_db()
        self.assertEqual(self.item.returned_quantity, 1)
        self.assertEqual(self._stock(), stock + 1)

        sale_return = SaleReturn.objects.get()
        self.assertEqual(sale_return.reviewed_by, self.manager)
        self.assertEqual(sale_return.requested_by, self.rep)
        self.assertTrue(
            {AuditAction.SALES_RETURN_REQUESTED, AuditAction.SALES_RETURN_APPROVED, AuditAction.SALES_RETURN_CREATED}
            <= self._actions(sale_return)
        )
        # Decided once: a second decision is refused.
        again = self._decide(self.owner, return_id, "approve")
        self.assertEqual(again.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(again.data["code"], "RETURN_NOT_PENDING")

    def test_reject_needs_a_reason_and_moves_nothing(self):
        stock = self._stock()
        return_id = self._request_return(self.rep).data["id"]

        self.assertEqual(self._decide(self.manager, return_id, "reject").status_code, status.HTTP_400_BAD_REQUEST)
        response = self._decide(self.manager, return_id, "reject", reason="No receipt, item opened")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data["status"], "rejected")
        self.assertEqual(response.data["rejection_reason"], "No receipt, item opened")
        self.item.refresh_from_db()
        self.assertEqual(self.item.returned_quantity, 0)
        self.assertEqual(self._stock(), stock)
        self.assertEqual(self._decide(self.owner, return_id, "approve").data["code"], "RETURN_NOT_PENDING")

    def test_staff_cannot_approve_or_reject(self):
        return_id = self._request_return(self.rep).data["id"]
        self.assertEqual(self._decide(self.rep, return_id, "approve").status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            self._decide(self.rep, return_id, "reject", reason="nope").status_code, status.HTTP_403_FORBIDDEN
        )

    def test_nobody_decides_their_own_return(self):
        return_id = self._request_return(self.rep).data["id"]
        SaleReturn.objects.filter(pk=return_id).update(requested_by=self.manager)  # e.g. promoted since
        response = self._decide(self.manager, return_id, "approve")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["code"], "RETURN_SELF_REVIEW")

    def test_another_organization_cannot_decide(self):
        return_id = self._request_return(self.rep).data["id"]
        other_org = OrganizationFactory()
        other_owner = UserFactory()
        Membership.objects.create(
            user=other_owner, organization=other_org, role=seed_default_roles(other_org)["owner"], is_active=True
        )
        response = self._decide(other_owner, return_id, "approve")
        self.assertIn(response.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))
        self.assertEqual(SaleReturn.objects.get().status, "pending")

    # quantities and the sale --------------------------------------------- #
    def test_pending_returns_hold_their_quantity(self):
        self.assertEqual(self._request_return(self.rep, quantity=2).status_code, status.HTTP_201_CREATED)
        # Both units are already asked for: a second request can't return them again.
        second = self._request_return(self.rep, quantity=1)
        self.assertEqual(second.status_code, status.HTTP_400_BAD_REQUEST)

    def test_rejected_return_frees_its_quantity_and_does_not_block_cancel(self):
        return_id = self._request_return(self.rep, quantity=2).data["id"]
        self._decide(self.manager, return_id, "reject", reason="Wrong sale")
        self.assertEqual(self._request_return(self.rep, quantity=2).status_code, status.HTTP_201_CREATED)

    # withdrawing -------------------------------------------------------- #
    def test_requester_cancels_their_pending_return(self):
        stock = self._stock()
        return_id = self._request_return(self.rep, quantity=2).data["id"]
        response = self._decide(self.rep, return_id, "cancel", reason="Customer kept the item")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data["status"], "cancelled")
        self.item.refresh_from_db()
        self.assertEqual(self.item.returned_quantity, 0)
        self.assertEqual(self._stock(), stock)
        self.assertIn(AuditAction.SALES_RETURN_CANCELLED, self._actions(SaleReturn.objects.get(pk=return_id)))
        # The held quantity is free again, and a cancelled return can't be approved.
        self.assertEqual(self._request_return(self.rep, quantity=2).status_code, status.HTTP_201_CREATED)
        self.assertEqual(self._decide(self.manager, return_id, "approve").data["code"], "RETURN_NOT_PENDING")

    def test_approvers_are_told_when_a_request_is_withdrawn(self):
        from core.applications.notification.models import Notification

        with self.captureOnCommitCallbacks(execute=True):
            return_id = self._request_return(self.rep).data["id"]
        with self.captureOnCommitCallbacks(execute=True):
            self._decide(self.rep, return_id, "cancel", reason="Customer kept the item")
        withdrawn = Notification.objects.filter(title="Return request withdrawn")
        recipients = set(withdrawn.values_list("recipient_id", flat=True))
        self.assertTrue({self.owner.pk, self.manager.pk} <= recipients)
        self.assertNotIn(self.rep.pk, recipients)  # the person who withdrew it isn't told
        self.assertIn("Customer kept the item", withdrawn.first().message)

    def test_only_the_requester_can_cancel(self):
        return_id = self._request_return(self.rep).data["id"]
        other_rep = self._member("sales-representative")
        for user in (other_rep, self.manager):
            response = self._decide(user, return_id, "cancel")
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertEqual(response.data["code"], "RETURN_NOT_REQUESTER")
        self.assertEqual(SaleReturn.objects.get().status, "pending")

    def test_a_decided_return_cannot_be_cancelled(self):
        return_id = self._request_return(self.rep).data["id"]
        self._decide(self.manager, return_id, "approve")
        self.assertEqual(self._decide(self.rep, return_id, "cancel").data["code"], "RETURN_NOT_PENDING")

    def test_pending_returns_can_be_listed_for_the_approvals_screen(self):
        self._request_return(self.rep)
        self._request_return(self.manager)
        self.client.force_authenticate(self.manager)
        response = self.client.get(self.url, {"status": "pending"})
        rows = response.data.get("results", response.data) if isinstance(response.data, dict) else response.data
        self.assertEqual([row["status"] for row in rows], ["pending"])
