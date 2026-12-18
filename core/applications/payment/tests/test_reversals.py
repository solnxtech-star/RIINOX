"""Reversing payments recorded by mistake (customer and supplier), and voiding a supplier invoice."""

from __future__ import annotations

from decimal import Decimal

from django.utils import timezone

from core.applications.inventory.tests.factories import ProductFactory
from core.applications.invoice.models import PurchaseInvoice
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.models import AuditLog
from core.applications.payment.models import InvoicePayment, PurchasePayment
from core.applications.payment.tests.test_payments_api import PaymentAPITestBase, dashed
from core.applications.purchase.models import Purchase, PurchaseItem
from core.applications.transactions.models import FinancialLedgerEntry, Transaction
from core.applications.users.models import Membership, Role
from core.applications.users.tests.factories import UserFactory
from core.applications.vendors.models import Vendor
from core.helper.enums import (
    AccountNameChoices,
    InvoiceStatusChoices,
    PaymentStatus,
    PurchasePaymentStatusChoices,
    TransactionTypeChoices,
)


def _ledger(payment):
    trx = Transaction.objects.filter(
        object_id__in=[str(payment.pk), payment.pk.hex],
        transaction_type=TransactionTypeChoices.PAYMENT_REVERSED,
    )
    return {
        (e.account_name, e.debit, e.credit)
        for e in FinancialLedgerEntry.objects.filter(transaction__in=trx)
    }


class CustomerPaymentReversalTests(PaymentAPITestBase):
    def setUp(self):
        super().setUp()
        self.admin = UserFactory()
        Membership.objects.create(user=self.admin, organization=self.org,
                                  role=Role.objects.get(organization=self.org, slug="administrator"))

    def _reverse(self, receipt_id, user=None, reason="Customer's transfer bounced"):
        return self._as(user or self.owner).post(
            f"{self.url}{receipt_id}/reverse/", {"reason": reason}, format="json")

    def test_reversal_puts_the_money_back_on_the_invoice(self):
        first = self._pay(amount="20000.00").json()["id"]
        self._pay(amount="30000.00")
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, InvoiceStatusChoices.PAID)

        response = self._reverse(first)
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertTrue(body["is_voided"])
        self.assertEqual(body["void_reason"], "Customer's transfer bounced")
        self.assertIsNotNone(body["voided_at"])

        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid, Decimal("30000.00"))
        self.assertEqual(self.invoice.status, InvoiceStatusChoices.PARTIALLY_PAID)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.balance, Decimal("20000.00"))

        receipt = InvoicePayment.objects.select_related("payment").get(pk=first)
        self.assertEqual(receipt.payment.status, PaymentStatus.CANCELLED)
        self.assertEqual(_ledger(receipt.payment), {
            (AccountNameChoices.ACCOUNTS_RECEIVABLE, Decimal("20000.00"), Decimal("0.00")),
            (AccountNameChoices.CASH_BANK, Decimal("0.00"), Decimal("20000.00")),
        })
        log = AuditLog.objects.get(action=AuditAction.INVOICE_PAYMENT_REVERSED)
        self.assertEqual(log.actor, self.owner)

    def test_reversing_the_only_payment_returns_the_invoice_to_confirmed(self):
        receipt_id = self._pay(amount="50000.00").json()["id"]
        self.assertEqual(self._reverse(receipt_id).status_code, 200)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid, Decimal("0.00"))
        self.assertEqual(self.invoice.status, InvoiceStatusChoices.CONFIRMED)

    def test_second_reversal_is_a_safe_retry(self):
        receipt_id = self._pay(amount="20000.00").json()["id"]
        self.assertEqual(self._reverse(receipt_id).status_code, 200)
        again = self._reverse(receipt_id)
        self.assertEqual(again.status_code, 200, again.content)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid, Decimal("0.00"))
        self.assertEqual(Transaction.objects.filter(
            transaction_type=TransactionTypeChoices.PAYMENT_REVERSED).count(), 1)

    def test_reason_is_required(self):
        receipt_id = self._pay(amount="20000.00").json()["id"]
        response = self._reverse(receipt_id, reason="  ")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(InvoicePayment.objects.get(pk=receipt_id).is_voided)

    def test_only_owner_and_administrator_can_reverse(self):
        receipt_id = self._pay(amount="10000.00").json()["id"]
        for user in (self.accountant, self.front_desk, self.lekki_rep):
            self.assertEqual(self._reverse(receipt_id, user=user).status_code, 403)
        self.assertFalse(InvoicePayment.objects.get(pk=receipt_id).is_voided)
        self.assertEqual(self._reverse(receipt_id, user=self.admin).status_code, 200)

    def test_unknown_payment_is_404(self):
        response = self._reverse("00000000-0000-0000-0000-000000000000")
        self.assertEqual(response.status_code, 404, response.content)


class SupplierPaymentReversalAndInvoiceVoidTests(PaymentAPITestBase):
    def setUp(self):
        super().setUp()
        self.product = ProductFactory(organization=self.org)
        self.vendor = Vendor.objects.create(organization=self.org, company_name="Apapa Traders")
        self.purchase = Purchase.objects.create(organization=self.org, vendor=self.vendor,
                                                warehouse=self.lekki, ordered_by=self.owner)
        self.item = PurchaseItem.objects.create(purchase=self.purchase, product=self.product,
                                                quantity_ordered=20, purchase_cost=10)
        self.purchase_url = f"/api/organizations/{dashed(self.org.pk)}/purchases/{dashed(self.purchase.pk)}/"
        client = self._as(self.owner)
        received = client.post(f"{self.purchase_url}receive/", {"items_received": [
            {"item_id": str(self.item.id), "quantity_received": 20}]}, format="json")
        self.assertEqual(received.status_code, 200, received.content)

    def _pay_supplier(self, amount="100.00"):
        response = self._as(self.owner).post(f"{self.purchase_url}payments/", {
            "amount": amount, "method": "bank_transfer",
            "payment_date": timezone.localdate().isoformat(),
        }, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["id"]

    def _supplier_invoice(self):
        response = self._as(self.owner).post(f"{self.purchase_url}purchase-invoice/", {
            "vendor_invoice_number": "VEN-INV-100",
            "invoice_type": "supplier_invoice",
            "issue_date": timezone.localdate().isoformat(),
            "due_date": timezone.localdate().isoformat(),
            "items": [{"purchase_item_id": str(self.item.id), "invoice_quantity": 20, "unit_cost": "10.00"}],
        }, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["id"]

    def _reverse(self, payment_id, user=None):
        return self._as(user or self.owner).post(
            f"{self.purchase_url}payments/{payment_id}/reverse/", {"reason": "Paid the wrong supplier"},
            format="json")

    def _void(self, invoice_id, reason="Supplier sent a corrected invoice"):
        return self._as(self.owner).post(
            f"{self.purchase_url}purchase-invoice/{invoice_id}/void/", {"reason": reason}, format="json")

    def test_supplier_payment_reversal(self):
        payment_id = self._pay_supplier("100.00")
        self.assertEqual(self._reverse(payment_id, user=self.accountant).status_code, 403)

        response = self._reverse(payment_id)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["void_reason"], "Paid the wrong supplier")

        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.amount_paid, Decimal("0.00"))
        self.assertEqual(self.purchase.payment_status, PurchasePaymentStatusChoices.UNPAID)
        row = PurchasePayment.objects.select_related("payment").get(pk=payment_id)
        self.assertTrue(row.is_voided)
        self.assertEqual(_ledger(row.payment), {
            (AccountNameChoices.CASH_BANK, Decimal("100.00"), Decimal("0.00")),
            (AccountNameChoices.ACCOUNTS_PAYABLE, Decimal("0.00"), Decimal("100.00")),
        })
        self.assertTrue(AuditLog.objects.filter(action=AuditAction.PURCHASE_PAYMENT_REVERSED).exists())

    def test_supplier_invoice_void_needs_no_live_payments(self):
        invoice_id = self._supplier_invoice()
        payment_id = self._pay_supplier("50.00")

        blocked = self._void(invoice_id)
        self.assertEqual(blocked.status_code, 400, blocked.content)
        self.assertEqual(self._void(invoice_id, reason="").status_code, 400)

        self.assertEqual(self._reverse(payment_id).status_code, 200)
        response = self._void(invoice_id)
        self.assertEqual(response.status_code, 200, response.content)

        invoice = PurchaseInvoice.objects.get(pk=invoice_id)
        self.assertEqual(invoice.status, InvoiceStatusChoices.CANCELLED)
        self.assertEqual(invoice.void_reason, "Supplier sent a corrected invoice")
        self.assertTrue(AuditLog.objects.filter(action=AuditAction.PURCHASE_INVOICE_VOIDED).exists())
        # The purchase order and its stock are untouched.
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.items.get().quantity_received, 20)
        # A second void is a safe retry.
        self.assertEqual(self._void(invoice_id).status_code, 200)
