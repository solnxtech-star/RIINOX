"""Credit notes: a completed return reduces what the customer owes first, and refunds the rest."""

from __future__ import annotations

import uuid
from decimal import Decimal

from django.utils import timezone
from rest_framework.test import APITestCase

from core.applications.customers.models import Customer
from core.applications.inventory.services import create_opening_stock
from core.applications.inventory.tests.factories import (
    OrganizationFactory,
    ProductFactory,
    StockLocationFactory,
    UserFactory,
)
from core.applications.invoice.models import CreditNote, Invoice
from core.applications.invoice.services.sales_adapters import invoice_has_payments
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.models import AuditLog
from core.applications.sales.models import Sale, SaleItem
from core.applications.transactions.models import FinancialLedgerEntry, Transaction
from core.applications.users.models import Membership
from core.applications.users.services import seed_default_roles
from core.helper.enums import AccountNameChoices, InvoiceStatusChoices, TransactionTypeChoices


class CreditNoteTests(APITestCase):
    def setUp(self):
        self.org = OrganizationFactory()
        plan = self.org.subscription.plan
        plan.max_transactions_per_month = None
        plan.save(update_fields=["max_transactions_per_month"])
        self.owner = UserFactory()
        Membership.objects.create(user=self.owner, organization=self.org,
                                  role=seed_default_roles(self.org)["owner"], is_active=True)
        self.client.force_authenticate(self.owner)

        self.location = StockLocationFactory(warehouse__organization=self.org)
        self.product = ProductFactory(organization=self.org)
        create_opening_stock(self.product, None, None, self.location.warehouse, 100, self.owner)
        self.customer = Customer.objects.create(organization=self.org, name="Chinedu Builders")
        self.sale = Sale.objects.create(
            sale_id=f"SALE-{uuid.uuid4().hex[:6]}", organization=self.org, customer=self.customer,
            location=self.location, sales_rep=self.owner, subtotal=Decimal("30000.00"), total=Decimal("30000.00"),
        )
        self.item = SaleItem.objects.create(
            sale=self.sale, product=self.product, product_name=self.product.name,
            quantity=2, unit_price=Decimal("15000.00"),
        )
        self.invoice = Invoice.objects.create(
            organization=self.org, customer=self.customer, warehouse=self.location.warehouse, sale=self.sale,
            invoice_number=f"INV-{uuid.uuid4().hex[:6].upper()}", due_date=timezone.localdate(),
            status=InvoiceStatusChoices.CONFIRMED, subtotal=Decimal("30000.00"), total=Decimal("30000.00"),
            currency="NGN",
        )
        self.org_url = f"/api/organizations/{uuid.UUID(str(self.org.id))}/"

    def _pay(self, amount):
        response = self.client.post(f"{self.org_url}payments/", {
            "invoice_id": str(self.invoice.pk), "amount": amount, "method": "bank_transfer",
        }, format="json")
        self.assertEqual(response.status_code, 201, response.content)

    def _return(self, quantity):
        response = self.client.post(f"{self.org_url}sales/returns/", {
            "original_sale": str(self.sale.id),
            "return_reason": "Wrong tile shade",
            "items": [{"sale_item": str(self.item.id), "quantity": quantity}],
        }, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data["status"], "completed")
        return response.data

    def _refund_ledger(self):
        trx = Transaction.objects.filter(transaction_type=TransactionTypeChoices.REFUND)
        return {(e.account_name, e.debit, e.credit)
                for e in FinancialLedgerEntry.objects.filter(transaction__in=trx)}

    def test_credit_sale_return_reduces_the_balance(self):
        body = self._return(1)
        note = body["credit_note"]
        self.assertIsNotNone(note)
        self.assertTrue(note["credit_note_number"].startswith("CN-"))
        self.assertEqual(Decimal(note["amount"]), Decimal("15000.00"))
        self.assertEqual(Decimal(note["applied_amount"]), Decimal("15000.00"))
        self.assertEqual(Decimal(note["refunded_amount"]), Decimal("0.00"))

        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.credited_amount, Decimal("15000.00"))
        self.assertEqual(self.invoice.balance_due, Decimal("15000.00"))
        self.assertEqual(self.invoice.status, InvoiceStatusChoices.CONFIRMED)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.balance, Decimal("15000.00"))
        self.assertEqual(self._refund_ledger(), set())
        self.assertTrue(AuditLog.objects.filter(action=AuditAction.INVOICE_CREDIT_NOTE_ISSUED).exists())

        detail = self.client.get(f"{self.org_url}invoices/{self.invoice.pk}/")
        self.assertEqual(detail.status_code, 200, detail.content)
        self.assertEqual(Decimal(detail.json()["credited_amount"]), Decimal("15000.00"))
        self.assertEqual(len(detail.json()["credit_notes"]), 1)

        # Credits count as activity: the invoice can no longer be voided-and-corrected.
        self.assertTrue(invoice_has_payments(self.invoice))

    def test_paid_sale_return_is_refunded(self):
        self._pay("30000.00")
        note = self._return(1)["credit_note"]
        self.assertEqual(Decimal(note["applied_amount"]), Decimal("0.00"))
        self.assertEqual(Decimal(note["refunded_amount"]), Decimal("15000.00"))

        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.credited_amount, Decimal("0.00"))
        self.assertEqual(self.invoice.status, InvoiceStatusChoices.PAID)
        self.assertEqual(self._refund_ledger(), {
            (AccountNameChoices.ACCOUNTS_RECEIVABLE, Decimal("15000.00"), Decimal("0.00")),
            (AccountNameChoices.CASH_BANK, Decimal("0.00"), Decimal("15000.00")),
        })

    def test_part_paid_return_settles_the_balance_then_refunds_the_rest(self):
        self._pay("20000.00")  # NGN 10,000 still owed
        note = self._return(2)["credit_note"]  # NGN 30,000 back
        self.assertEqual(Decimal(note["applied_amount"]), Decimal("10000.00"))
        self.assertEqual(Decimal(note["refunded_amount"]), Decimal("20000.00"))

        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.balance_due, Decimal("0.00"))
        self.assertEqual(self.invoice.status, InvoiceStatusChoices.PAID)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.balance, Decimal("0.00"))
        self.assertEqual(CreditNote.objects.count(), 1)
