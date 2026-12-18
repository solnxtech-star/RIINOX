"""Split payments: one payment made with several methods (e.g. part cash, part transfer)."""

from __future__ import annotations

import uuid
from decimal import Decimal

from rest_framework.test import APITestCase

from core.applications.customers.models import Customer
from core.applications.inventory.services import create_opening_stock
from core.applications.inventory.tests.factories import (
    OrganizationFactory,
    ProductFactory,
    StockLocationFactory,
    UserFactory,
)
from core.applications.invoice.models import Invoice
from core.applications.payment.models import InvoicePayment
from core.applications.payment.tests.test_payments_api import PaymentAPITestBase
from core.applications.users.models import Membership
from core.applications.users.services import seed_default_roles
from core.helper.enums import InvoiceStatusChoices


def _parts(*parts):
    return [{"method": method, "amount": amount, **({"reference": ref} if ref else {})}
            for method, amount, ref in parts]


class SplitDebtPaymentTests(PaymentAPITestBase):
    """POST /payments/ with `payments` (invoice of NGN 50,000)."""

    def _split(self, *parts, **extra):
        body = {"invoice_id": str(self.invoice.pk), "payments": _parts(*parts), **extra}
        return self._as(self.owner).post(self.url, body, format="json")

    def test_each_method_is_its_own_line_sharing_a_group(self):
        response = self._split(("cash", "10000.00", None), ("bank_transfer", "20000.00", "TRF-881"))
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertIsNotNone(body["tender_group"])
        self.assertEqual([(p["method"], p["amount"]) for p in body["split_parts"]],
                         [("cash", "10000.00"), ("bank_transfer", "20000.00")])

        rows = InvoicePayment.objects.filter(invoice=self.invoice)
        self.assertEqual(rows.count(), 2)
        self.assertEqual(len({row.tender_group for row in rows}), 1)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid, Decimal("30000.00"))
        self.assertEqual(self.invoice.status, InvoiceStatusChoices.PARTIALLY_PAID)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.balance, Decimal("20000.00"))

    def test_cash_gives_the_change(self):
        response = self._split(("bank_transfer", "30000.00", None), ("cash", "25000.00", None))
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["change_due"], "5000.00")
        amounts = dict(InvoicePayment.objects.filter(invoice=self.invoice).values_list("payment__method", "amount"))
        self.assertEqual(amounts, {"bank_transfer": Decimal("30000.00"), "cash": Decimal("20000.00")})
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, InvoiceStatusChoices.PAID)

    def test_non_cash_parts_cannot_exceed_the_balance(self):
        response = self._split(("bank_transfer", "40000.00", None), ("pos", "20000.00", None))
        self.assertEqual(response.status_code, 409, response.content)  # same as a single non-cash overpayment
        self.assertEqual(response.json()["code"], "PAYMENT_EXCEEDS_BALANCE")
        self.assertFalse(InvoicePayment.objects.filter(invoice=self.invoice).exists())

    def test_bad_requests(self):
        one_part = self._split(("cash", "10000.00", None))
        self.assertEqual(one_part.status_code, 400, one_part.content)
        with_method = self._split(("cash", "1.00", None), ("pos", "1.00", None), method="cash")
        self.assertEqual(with_method.status_code, 400, with_method.content)
        same_ref = self._split(("pos", "1.00", "X-1"), ("bank_transfer", "1.00", "X-1"))
        self.assertEqual(same_ref.status_code, 400, same_ref.content)
        self.assertFalse(InvoicePayment.objects.filter(invoice=self.invoice).exists())

    def test_resending_the_same_references_is_a_safe_retry(self):
        parts = (("pos", "10000.00", "POS-1"), ("bank_transfer", "5000.00", "TRF-1"))
        first = self._split(*parts)
        self.assertEqual(first.status_code, 201, first.content)
        again = self._split(*parts)
        self.assertEqual(again.status_code, 200, again.content)
        self.assertTrue(again.json()["replayed"])
        self.assertEqual(InvoicePayment.objects.filter(invoice=self.invoice).count(), 2)

    def test_one_part_can_be_reversed_alone(self):
        self._split(("cash", "10000.00", None), ("bank_transfer", "20000.00", "TRF-BOUNCE"))
        transfer = InvoicePayment.objects.get(payment__reference="TRF-BOUNCE")
        response = self._as(self.owner).post(f"{self.url}{transfer.pk}/reverse/",
                                             {"reason": "Transfer bounced"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid, Decimal("10000.00"))
        self.assertEqual([p["is_voided"] for p in response.json()["split_parts"]], [False, True])


class SplitCheckoutTests(APITestCase):
    def setUp(self):
        self.org = OrganizationFactory()
        self.owner = UserFactory()
        Membership.objects.create(user=self.owner, organization=self.org,
                                  role=seed_default_roles(self.org)["owner"], is_active=True)
        self.client.force_authenticate(self.owner)
        self.location = StockLocationFactory(warehouse__organization=self.org)
        self.product = ProductFactory(organization=self.org, customer_sale_price=Decimal("15000.00"))
        create_opening_stock(self.product, None, None, self.location.warehouse, 100, self.owner)
        self.customer = Customer.objects.create(organization=self.org, name="Emeka Hardware")
        self.url = f"/api/organizations/{uuid.UUID(str(self.org.id))}/sales/"

    def _sell(self, **payment):
        return self.client.post(self.url, {
            "customer": str(self.customer.pk),
            "location": str(self.location.pk),
            "items": [{"product": str(self.product.pk), "quantity": 2}],
            **payment,
        }, format="json")

    def test_sale_paid_part_cash_part_transfer(self):
        response = self._sell(payments=_parts(("cash", "10000.00", None), ("bank_transfer", "20000.00", None)))
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual(body["payment_status"], "paid")
        lines = body["payments"]
        self.assertEqual([(p["method"], p["amount"]) for p in lines],
                         [("cash", "10000.00"), ("bank_transfer", "20000.00")])
        self.assertEqual(len({p["tender_group"] for p in lines}), 1)
        invoice = Invoice.objects.get(sale_id=body["id"])
        self.assertEqual(invoice.status, InvoiceStatusChoices.PAID)

    def test_single_payment_still_works_and_shows_one_line(self):
        response = self._sell(payment={"method": "pos"})
        self.assertEqual(response.status_code, 201, response.content)
        lines = response.json()["payments"]
        self.assertEqual(len(lines), 1)
        self.assertIsNone(lines[0]["tender_group"])

    def test_payment_and_payments_together_are_refused(self):
        response = self._sell(payment={"method": "cash"},
                              payments=_parts(("cash", "1.00", None), ("pos", "1.00", None)))
        self.assertEqual(response.status_code, 400, response.content)
