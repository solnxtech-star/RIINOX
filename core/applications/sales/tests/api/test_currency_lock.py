"""Money is always recorded in the organization's currency (no exchange rates, no mixed totals)."""

from __future__ import annotations

from decimal import Decimal

from rest_framework import status

from core.applications.payment.exceptions import PaymentValidationError
from core.applications.sales.models import Sale
from core.applications.sales.tests.api.test_views import SalesAPIBase


class CurrencyLockTests(SalesAPIBase):
    def _sale(self, **extra):
        return self.client.post(self.sales_url, {
            "customer": str(self.customer.id),
            "location": str(self.location.id),
            "items": [{"product": str(self.product.id), "product_name": self.product.name,
                       "quantity": 1, "unit_price": "20.00"}],
            **extra,
        }, format="json")

    def test_a_non_naira_shop_can_sell_without_sending_a_currency(self):
        # Used to default to NGN, so a Ghanaian shop's invoice was refused and every sale failed.
        self.org.currency = "GHS"
        self.org.save(update_fields=["currency"])
        response = self._sale()
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        self.assertEqual(Sale.objects.get(pk=response.data["id"]).currency, "GHS")

    def test_a_sale_in_another_currency_is_refused(self):
        self.org.currency = "NGN"
        self.org.save(update_fields=["currency"])
        response = self._sale(currency="USD")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.content)
        self.assertEqual(response.json()["code"], "CURRENCY_MISMATCH")

    def test_the_organizations_own_currency_is_accepted(self):
        self.org.currency = "NGN"
        self.org.save(update_fields=["currency"])
        self.assertEqual(self._sale(currency="ngn").status_code, status.HTTP_201_CREATED)

    def test_a_payment_in_another_currency_is_refused(self):
        from core.applications.invoice.models import Invoice
        from core.applications.payment.services.payments import record_invoice_payment

        self.org.currency = "NGN"
        self.org.save(update_fields=["currency"])
        response = self._sale()
        invoice = Invoice.objects.filter(sale_id=response.data["id"]).first()
        self.assertIsNotNone(invoice)
        with self.assertRaises(PaymentValidationError):
            record_invoice_payment(invoice, amount=Decimal("1.00"), method="cash", actor=self.owner, currency="USD")
