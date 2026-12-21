"""The sale response carries its current invoice, so screens don't page through invoices to find it."""

from __future__ import annotations

from types import SimpleNamespace
from datetime import datetime, timezone as dt_timezone

from django.test import SimpleTestCase

from core.applications.invoice.models import Invoice
from core.applications.sales.api.serializers import current_invoice
from core.applications.sales.tests.api.test_carts import CartTestBase


def _same(a, b) -> bool:
    return str(a).replace("-", "") == str(b).replace("-", "")


class SaleInvoiceLinkTests(CartTestBase):
    def _checkout(self):
        self._as(self.owner)
        cart_id = self._cart()
        self.assertIn(self._add(cart_id, quantity=2).status_code, (200, 201))
        self.client.patch(f"{self.base}{cart_id}/", {"customer_id": str(self.customer.pk)}, format="json")
        response = self.client.post(f"{self.base}{cart_id}/checkout/",
                                    {"payment": {"method": "cash", "amount": "200.00"}}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def test_checkout_detail_and_list_return_the_invoice(self):
        sale = self._checkout()
        invoice = Invoice.objects.get(sale_id=sale["id"])
        self.assertTrue(_same(sale["invoice_id"], invoice.pk))
        self.assertEqual(sale["invoice"]["invoice_number"], invoice.invoice_number)
        self.assertEqual(sale["invoice"]["status"], invoice.status)

        sales_url = f"/api/organizations/{self.org.pk}/sales/"
        detail = self.client.get(f"{sales_url}{sale['id']}/").json()
        self.assertTrue(_same(detail["invoice_id"], invoice.pk))
        listed = self.client.get(sales_url).json()["results"][0]
        self.assertTrue(_same(listed["invoice_id"], invoice.pk))

        customer_sales = self.client.get(
            f"/api/organizations/{self.org.pk}/customers/{self.customer.pk}/sales/"
        ).json()["results"]
        self.assertTrue(_same(customer_sales[0]["invoice_id"], invoice.pk))


class CurrentInvoiceTests(SimpleTestCase):
    """Which invoice counts when a sale has several (void and correct)."""

    @staticmethod
    def _sale(*invoices):
        return SimpleNamespace(invoices=SimpleNamespace(all=lambda: list(invoices)))

    @staticmethod
    def _inv(pk, status, day):
        return SimpleNamespace(pk=pk, status=status, created_at=datetime(2026, 12, day, tzinfo=dt_timezone.utc))

    def test_newest_live_invoice_wins_over_voided_ones(self):
        voided = self._inv("a", "cancelled", 1)
        live = self._inv("b", "paid", 2)
        newer_voided = self._inv("c", "cancelled", 3)
        self.assertIs(current_invoice(self._sale(voided, live, newer_voided)), live)

    def test_all_voided_gives_the_newest_and_none_gives_none(self):
        old, new = self._inv("a", "cancelled", 1), self._inv("b", "cancelled", 2)
        self.assertIs(current_invoice(self._sale(old, new)), new)
        self.assertIsNone(current_invoice(self._sale()))
