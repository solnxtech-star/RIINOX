"""Supplier returns (return date, reason per line, returnable quantities) and purchase order status rules."""

from __future__ import annotations

from datetime import timedelta

from rest_framework.test import APITestCase

from core.applications.inventory.tests.factories import (
    OrganizationFactory,
    ProductFactory,
    UserFactory,
    WarehouseFactory,
)
from core.applications.purchase.models import Purchase, PurchaseItem
from core.applications.users.models import Membership
from core.applications.users.services import seed_default_roles
from core.applications.vendors.models import Vendor
from core.helper.enums import PurchaseStatusChoices
from core.helper.org_time import organization_today


class PurchaseTestBase(APITestCase):
    def setUp(self):
        self.org = OrganizationFactory()
        self.owner = UserFactory()
        Membership.objects.create(user=self.owner, organization=self.org,
                                  role=seed_default_roles(self.org)["owner"], is_active=True)
        self.warehouse = WarehouseFactory(organization=self.org)
        self.product = ProductFactory(organization=self.org)
        self.vendor = Vendor.objects.create(organization=self.org, company_name="Apapa Traders")
        self.purchase = Purchase.objects.create(organization=self.org, vendor=self.vendor,
                                                warehouse=self.warehouse, ordered_by=self.owner)
        self.item = PurchaseItem.objects.create(purchase=self.purchase, product=self.product,
                                                quantity_ordered=20, purchase_cost=10)
        self.client.force_authenticate(self.owner)
        self.base = f"/api/organizations/{self.org.id}/purchases/"
        self.url = f"{self.base}{self.purchase.id}/"

    def _receive(self, quantity):
        response = self.client.post(f"{self.url}receive/", {"items_received": [
            {"item_id": str(self.item.id), "quantity_received": quantity},
        ]}, format="json")
        self.assertEqual(response.status_code, 200, response.content)


class SupplierReturnTests(PurchaseTestBase):
    def test_return_date_line_reason_and_remaining_quantity(self):
        self._receive(10)
        line = self.client.get(self.url).json()["items"][0]
        self.assertEqual((line["quantity_returned"], line["quantity_returnable"]), (0, 10))

        yesterday = organization_today(self.org) - timedelta(days=1)
        response = self.client.post(f"{self.url}returns/", {
            "return_date": yesterday.isoformat(),
            "items": [{"purchase_item": str(self.item.id), "quantity": 3, "reason": "Torn bags"}],
        }, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual(body["return_date"], yesterday.isoformat())
        self.assertEqual(body["items"][0]["reason"], "Torn bags")

        line = self.client.get(self.url).json()["items"][0]
        self.assertEqual((line["quantity_returned"], line["quantity_returnable"]), (3, 7))

    def test_return_date_defaults_to_today_and_cannot_be_in_the_future(self):
        self._receive(5)
        response = self.client.post(f"{self.url}returns/", {
            "items": [{"purchase_item": str(self.item.id), "quantity": 1}],
        }, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["return_date"], organization_today(self.org).isoformat())

        tomorrow = organization_today(self.org) + timedelta(days=1)
        refused = self.client.post(f"{self.url}returns/", {
            "return_date": tomorrow.isoformat(),
            "items": [{"purchase_item": str(self.item.id), "quantity": 1}],
        }, format="json")
        self.assertEqual(refused.status_code, 400, refused.content)


class PurchaseStatusRuleTests(PurchaseTestBase):
    def _patch_status(self, value):
        return self.client.patch(self.url, {"status": value}, format="json")

    def test_draft_and_ordered_move_both_ways_before_goods_arrive(self):
        self.assertEqual(self._patch_status("ordered").status_code, 200)
        self.assertEqual(self._patch_status("draft").status_code, 200)

    def test_received_and_cancelled_need_their_own_actions(self):
        for value in ("received", "partially_received", "cancelled"):
            response = self._patch_status(value)
            self.assertEqual(response.status_code, 400, (value, response.content))
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.status, PurchaseStatusChoices.DRAFT)

        created = self.client.post(self.base, {
            "vendor": str(self.vendor.id), "warehouse": str(self.warehouse.id), "status": "received",
            "items": [{"product": str(self.product.id), "quantity_ordered": 1, "purchase_cost": "5.00"}],
        }, format="json")
        self.assertEqual(created.status_code, 400, created.content)

    def test_no_going_back_to_draft_after_goods_arrive(self):
        self._patch_status("ordered")
        self._receive(5)
        self.assertEqual(self._patch_status("draft").status_code, 400)
        self.assertEqual(self._patch_status("ordered").status_code, 400)
