"""Invoice PDF, emailing the invoice, and payment reminders (manual and automatic)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal

from django.core import mail
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from core.applications.customers.models import Customer
from core.applications.inventory.tests.factories import OrganizationFactory, ProductFactory, UserFactory
from core.applications.invoice.models import Invoice, InvoiceItem
from core.applications.invoice.services.delivery import MAX_EMAILS_PER_DAY
from core.applications.invoice.tasks import run_automatic_reminders
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.models import AuditLog
from core.applications.users.models import Membership
from core.applications.users.services import seed_default_roles
from core.applications.warehouse.models import Warehouse
from core.helper.enums import InvoiceStatusChoices


class InvoiceDeliveryTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.org = OrganizationFactory(name="Bola & Sons Building Supplies")
        self.org.email = "accounts@bolaandsons.ng"
        self.org.phone = "+2348031234567"
        self.org.footer_text = "Thank you for building with us."
        self.org.save(update_fields=["email", "phone", "footer_text"])
        self.owner = UserFactory()
        Membership.objects.create(user=self.owner, organization=self.org,
                                  role=seed_default_roles(self.org)["owner"], is_active=True)
        self.client.force_authenticate(self.owner)
        self.branch = Warehouse.objects.create(organization=self.org, name="Ikeja", code="IKJ", is_default=True)
        self.customer = Customer.objects.create(organization=self.org, name="Tunde Okafor", email="tunde@example.ng")
        self.product = ProductFactory(organization=self.org, name="Cement 50kg")
        self.invoice = self._invoice()
        self.base = f"/api/organizations/{uuid.UUID(str(self.org.id))}/invoices/"

    def _invoice(self, *, status=InvoiceStatusChoices.CONFIRMED, due_in_days=7, paid="0.00", email="tunde@example.ng"):
        invoice = Invoice.objects.create(
            organization=self.org, customer=self.customer, warehouse=self.branch,
            customer_name="Tunde Okafor", customer_email=email,
            invoice_number=f"INV-{uuid.uuid4().hex[:6].upper()}",
            due_date=timezone.localdate() + timedelta(days=due_in_days), status=status,
            subtotal=Decimal("45000.00"), total=Decimal("45000.00"), amount_paid=Decimal(paid), currency="NGN",
            issued_at=None if status == InvoiceStatusChoices.DRAFT else timezone.now(),
        )
        InvoiceItem.objects.create(invoice=invoice, product=self.product, description="Cement 50kg",
                                   quantity=5, unit_price=Decimal("9000.00"))
        return invoice

    def _url(self, invoice, action):
        return f"{self.base}{invoice.pk}/{action}/"

    # PDF ------------------------------------------------------------------ #
    def test_pdf_download(self):
        response = self.client.get(self._url(self.invoice, "pdf") + "?download=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"%PDF"))

    def test_pdf_of_a_draft_is_available_too(self):
        draft = self._invoice(status=InvoiceStatusChoices.DRAFT)
        response = self.client.get(self._url(draft, "pdf"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("inline;", response["Content-Disposition"])

    # Email ---------------------------------------------------------------- #
    def test_email_invoice_to_the_customer(self):
        response = self.client.post(self._url(self.invoice, "email"), {"message": "Thanks for your order."},
                                    format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNotNone(response.json()["last_emailed_at"])

        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        self.assertEqual(sent.to, ["tunde@example.ng"])
        self.assertEqual(sent.reply_to, ["accounts@bolaandsons.ng"])
        self.assertIn(self.invoice.invoice_number, sent.subject)
        self.assertIn("Bola & Sons", sent.subject)  # not HTML-escaped in plain text
        self.assertIn("Thanks for your order.", sent.body)
        name, content, mimetype = sent.attachments[0]
        self.assertEqual(mimetype, "application/pdf")
        self.assertTrue(content.startswith(b"%PDF"))
        self.assertTrue(AuditLog.objects.filter(action=AuditAction.INVOICE_EMAILED).exists())

    def test_email_to_another_address(self):
        response = self.client.post(self._url(self.invoice, "email"), {"to": "procurement@example.ng"},
                                    format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(mail.outbox[0].to, ["procurement@example.ng"])

    def test_drafts_and_void_invoices_are_not_sent(self):
        draft = self._invoice(status=InvoiceStatusChoices.DRAFT)
        response = self.client.post(self._url(draft, "email"), {}, format="json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "INVOICE_NOT_SENDABLE")
        self.assertEqual(len(mail.outbox), 0)

    def test_no_email_address(self):
        Customer.objects.filter(pk=self.customer.pk).update(email="")
        invoice = self._invoice(email="")
        response = self.client.post(self._url(invoice, "email"), {}, format="json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()["code"], "NO_RECIPIENT_EMAIL")

    def test_daily_limit(self):
        for _ in range(MAX_EMAILS_PER_DAY):
            self.assertEqual(self.client.post(self._url(self.invoice, "email"), {}, format="json").status_code, 200)
        response = self.client.post(self._url(self.invoice, "email"), {}, format="json")
        self.assertEqual(response.status_code, 429, response.content)
        self.assertEqual(len(mail.outbox), MAX_EMAILS_PER_DAY)

    # Manual reminder -------------------------------------------------------- #
    def test_reminder_for_an_overdue_invoice(self):
        overdue = self._invoice(status=InvoiceStatusChoices.OVERDUE, due_in_days=-10, paid="15000.00")
        response = self.client.post(self._url(overdue, "remind"), {}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["reminder_count"], 1)
        self.assertIn("NGN 30,000.00", mail.outbox[0].body)
        self.assertIn("10 days ago", mail.outbox[0].body)
        log = AuditLog.objects.get(action=AuditAction.INVOICE_REMINDER_SENT)
        self.assertFalse(log.metadata["automatic"])

    def test_no_reminder_when_nothing_is_owed(self):
        paid = self._invoice(status=InvoiceStatusChoices.PAID, paid="45000.00")
        response = self.client.post(self._url(paid, "remind"), {}, format="json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(len(mail.outbox), 0)

    # Automatic reminders -------------------------------------------------- #
    def test_automatic_reminders_only_when_switched_on(self):
        overdue = self._invoice(status=InvoiceStatusChoices.OVERDUE, due_in_days=-10)
        self._invoice(status=InvoiceStatusChoices.OVERDUE, due_in_days=-3)  # not yet 7 days late

        self.assertEqual(run_automatic_reminders()["sent"], 0)  # off by default

        self.org.invoice_reminders_enabled = True
        self.org.invoice_reminder_interval_days = 7
        self.org.save(update_fields=["invoice_reminders_enabled", "invoice_reminder_interval_days"])
        self.assertEqual(run_automatic_reminders()["sent"], 1)
        overdue.refresh_from_db()
        self.assertEqual((overdue.reminder_count, overdue.auto_reminder_count), (1, 1))

        # The next run within the interval sends nothing more.
        self.assertEqual(run_automatic_reminders()["sent"], 0)

        # After the interval, again, up to 3 automatic reminders in all.
        for expected in (1, 1, 0):
            Invoice.objects.filter(pk=overdue.pk).update(last_reminded_at=timezone.now() - timedelta(days=8))
            self.assertEqual(run_automatic_reminders()["sent"], expected)
        overdue.refresh_from_db()
        self.assertEqual(overdue.auto_reminder_count, 3)
        self.assertEqual(len(mail.outbox), 3)
