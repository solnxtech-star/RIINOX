"""Archived invoices say who archived them (and when); unarchiving clears both."""

from __future__ import annotations

from core.applications.invoice.models import Invoice
from core.applications.invoice.tests.test_invoice_bulk_discounts import dashed
from core.applications.sales.tests.api.test_carts import CartTestBase


class InvoiceArchivedByTests(CartTestBase):
    def test_archive_and_unarchive(self):
        self._as(self.owner)
        cart_id = self._cart()
        self._add(cart_id, quantity=1)
        self.client.patch(f"{self.base}{cart_id}/", {"customer_id": str(self.customer.pk)}, format="json")
        sale = self.client.post(f"{self.base}{cart_id}/checkout/",
                                {"payment": {"method": "cash", "amount": "100.00"}}, format="json")
        self.assertEqual(sale.status_code, 201, sale.content)
        invoice = Invoice.objects.get(sale_id=sale.json()["id"])
        url = f"/api/organizations/{dashed(self.org.pk)}/invoices/{dashed(invoice.pk)}/"

        archived = self.client.post(f"{url}archive/", {}, format="json")
        self.assertEqual(archived.status_code, 200, archived.content)
        body = self.client.get(url).json()
        self.assertIsNotNone(body["archived_at"])
        self.assertEqual(str(body["archived_by"]["id"]), str(self.owner.pk))

        self.assertEqual(self.client.post(f"{url}unarchive/", {}, format="json").status_code, 200)
        body = self.client.get(url).json()
        self.assertIsNone(body["archived_at"])
        self.assertIsNone(body["archived_by"])
