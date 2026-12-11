"""Bulk discount rules on standalone invoices (real invoice ports: units priced from the product)."""

from __future__ import annotations

import uuid
from decimal import Decimal

from core.applications.invoice.models import Invoice
from core.applications.sales.tests.api.test_bulk_discounts import BulkPricingBase


def dashed(pk) -> str:
    return str(uuid.UUID(str(pk)))


class InvoiceBulkTests(BulkPricingBase):
    def setUp(self):
        super().setUp()
        plan = self.org.subscription.plan
        plan.max_transactions_per_month = None
        plan.save(update_fields=["max_transactions_per_month"])
        self.client.force_authenticate(self.owner)
        self.invoices = f"/api/organizations/{dashed(self.org.pk)}/invoices/"

    def _draft(self, quantity=4, **extra):
        body = {"customer_id": dashed(self.customer.pk), "warehouse_id": dashed(self.warehouse.pk),
                "lines": [{"product_id": dashed(self.product.pk), "quantity": quantity, "unit_name": "carton"}],
                **extra}
        response = self.client.post(self.invoices, body, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def test_standalone_invoice_applies_the_rule(self):
        body = self._draft()
        self.assertEqual(body["subtotal"], "4800.00")
        self.assertEqual(body["discount_amount"], "500.00")
        self.assertEqual(body["bulk_discount_amount"], "500.00")
        self.assertEqual(body["items"][0]["bulk_discount"], "500.00")

    def test_extra_discount_adds_on_top_and_edits_dont_double_count(self):
        body = self._draft(discount="200.00")
        self.assertEqual(body["discount_amount"], "700.00")

        # Editing the lines without resending `discount` keeps only the extra NGN 200.
        url = f"{self.invoices}{body['id']}/"
        edited = self.client.put(url, {"lines": [
            {"product_id": dashed(self.product.pk), "quantity": 5, "unit_name": "carton"},
        ]}, format="json")
        self.assertEqual(edited.status_code, 200, edited.content)
        self.assertEqual(edited.json()["discount_amount"], "700.00")

        # Dropping below the minimum removes the bulk part, the extra stays.
        edited = self.client.put(url, {"lines": [
            {"product_id": dashed(self.product.pk), "quantity": 2, "unit_name": "carton"},
        ]}, format="json")
        self.assertEqual(edited.json()["discount_amount"], "200.00")
        self.assertEqual(edited.json()["bulk_discount_amount"], "0.00")

    def test_unit_display_name_is_on_the_invoice_line(self):
        self.product.unit_conversions.update(display_name="Big carton (12)")
        body = self._draft(quantity=1)
        self.assertEqual(body["items"][0]["unit_display_name"], "Big carton (12)")

    def test_rep_without_discount_rights_still_gets_the_bulk_discount(self):
        self.client.force_authenticate(self.rep)
        body = self._draft()
        self.assertEqual(body["discount_amount"], "500.00")
        self.assertEqual(Invoice.objects.get(pk=body["id"]).discount_amount, Decimal("500.00"))
