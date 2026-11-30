"""
Standalone invoices end to end through the API (/api/organizations/{id}/invoices/):
draft -> edit -> confirm (stock out) -> void (stock back) / void-and-correct, archive,
list filters, summary, CSV export, audit trail, idempotency and permissions.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from core.applications.customers.models import Customer
from core.applications.inventory.models import Inventory
from core.applications.inventory.services import create_opening_stock
from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.inventory.tests.factories import ProductFactory
from core.applications.inventory.tests.factories import StockLocationFactory
from core.applications.inventory.tests.factories import UserFactory
from core.applications.invoice.models import Invoice
from core.applications.users.models import Membership
from core.applications.users.services import seed_default_roles
from core.helper.enums import InvoiceStatusChoices as S


def dashed(pk) -> str:
    return str(uuid.UUID(str(pk)))


class InvoiceAPITestBase(TestCase):
    def setUp(self):
        self.org = OrganizationFactory()
        plan = self.org.subscription.plan
        plan.max_transactions_per_month = None
        plan.save(update_fields=["max_transactions_per_month"])
        roles = seed_default_roles(self.org)

        self.owner = UserFactory()
        Membership.objects.create(user=self.owner, organization=self.org, role=roles["owner"], is_active=True)
        self.rep = UserFactory()  # CREATE_SALE + VIEW_INVOICES, but no CONFIRM_INVOICE / CANCEL_INVOICE / discount
        Membership.objects.create(user=self.rep, organization=self.org, role=roles["sales-representative"],
                                  is_active=True)

        self.warehouse = StockLocationFactory(warehouse__organization=self.org).warehouse
        self.product = ProductFactory(organization=self.org, customer_sale_price=Decimal("100.00"))
        create_opening_stock(self.product, None, None, self.warehouse, 10, self.owner)
        self.customer = Customer.objects.create(
            organization=self.org, name="Adaeze Stores", credit_limit=Decimal("1000000.00"), payment_terms_days=30,
        )

        self.base = f"/api/organizations/{dashed(self.org.pk)}/invoices/"
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    # helpers -------------------------------------------------------------- #
    def _as(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def _lines(self, quantity=2):
        return [{"product_id": dashed(self.product.pk), "quantity": quantity}]

    def _draft(self, client=None, quantity=2, **extra):
        body = {"customer_id": dashed(self.customer.pk), "warehouse_id": dashed(self.warehouse.pk),
                "lines": self._lines(quantity), **extra}
        return (client or self.client).post(self.base, body, format="json")

    def _url(self, invoice_id, action=""):
        return f"{self.base}{dashed(invoice_id)}/{action + '/' if action else ''}"

    def _stock(self):
        return sum(i.quantity for i in Inventory.objects.filter(product=self.product, warehouse=self.warehouse))

    def _confirmed(self, quantity=2):
        invoice_id = self._draft(quantity=quantity).json()["id"]
        response = self.client.post(self._url(invoice_id, "confirm"), {}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        return invoice_id


class DraftTests(InvoiceAPITestBase):
    def test_draft_is_priced_by_the_server_and_moves_no_stock(self):
        response = self._draft(quantity=3)
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual(body["status"], S.DRAFT)
        self.assertEqual(Decimal(body["subtotal"]), Decimal("300.00"))
        self.assertEqual(len(body["items"]), 1)
        self.assertEqual(self._stock(), 10)

    def test_client_prices_and_unknown_fields_are_refused(self):
        body = {"customer_id": dashed(self.customer.pk), "warehouse_id": dashed(self.warehouse.pk),
                "lines": [{"product_id": dashed(self.product.pk), "quantity": 1, "unit_price": "1.00"}]}
        self.assertEqual(self.client.post(self.base, body, format="json").status_code, 400)

    def test_same_idempotency_key_returns_the_same_draft(self):
        body = {"customer_id": dashed(self.customer.pk), "warehouse_id": dashed(self.warehouse.pk),
                "lines": self._lines()}
        first = self.client.post(self.base, body, format="json", headers={"idempotency-key": "draft-001"})
        again = self.client.post(self.base, body, format="json", headers={"idempotency-key": "draft-001"})
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(again.json()["id"], first.json()["id"])
        self.assertEqual(Invoice.objects.filter(organization=self.org).count(), 1)

    def test_draft_lines_can_be_replaced_until_confirmed(self):
        invoice_id = self._draft(quantity=2).json()["id"]
        edited = self.client.put(self._url(invoice_id), {"lines": self._lines(5)}, format="json")
        self.assertEqual(edited.status_code, 200, edited.content)
        self.assertEqual(Decimal(edited.json()["subtotal"]), Decimal("500.00"))

        self.client.post(self._url(invoice_id, "confirm"), {}, format="json")
        locked = self.client.put(self._url(invoice_id), {"lines": self._lines(1)}, format="json")
        self.assertEqual(locked.status_code, 409)
        self.assertEqual(locked.json()["code"], "INVALID_INVOICE_TRANSITION")

    def test_discount_needs_the_right(self):
        refused = self._draft(client=self._as(self.rep), discount="10.00")
        self.assertEqual(refused.status_code, 403)
        allowed = self._draft(discount="10.00")
        self.assertEqual(allowed.status_code, 201, allowed.content)
        self.assertEqual(Decimal(allowed.json()["discount_amount"]), Decimal("10.00"))


class ConfirmAndVoidTests(InvoiceAPITestBase):
    def test_confirm_takes_stock_once_and_raises_the_customer_balance(self):
        invoice_id = self._draft(quantity=4).json()["id"]
        confirmed = self.client.post(self._url(invoice_id, "confirm"), {}, format="json")
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        self.assertEqual(confirmed.json()["status"], S.CONFIRMED)
        self.assertEqual(self._stock(), 6)
        self.customer.refresh_from_db()
        self.assertGreater(self.customer.balance, 0)

        twice = self.client.post(self._url(invoice_id, "confirm"), {}, format="json")
        self.assertEqual(twice.status_code, 409)
        self.assertEqual(self._stock(), 6)  # a double submit never deducts twice

    def test_not_enough_stock_changes_nothing(self):
        invoice_id = self._draft(quantity=50).json()["id"]
        response = self.client.post(self._url(invoice_id, "confirm"), {}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "INSUFFICIENT_STOCK")
        self.assertEqual(Invoice.objects.get(pk=invoice_id).status, S.DRAFT)
        self.assertEqual(self._stock(), 10)

    def test_confirming_needs_the_confirm_right(self):
        invoice_id = self._draft(client=self._as(self.rep)).json()["id"]
        self.assertEqual(self._as(self.rep).post(self._url(invoice_id, "confirm"), {}, format="json").status_code,
                         403)

    def test_void_returns_the_stock_and_keeps_the_record(self):
        invoice_id = self._confirmed(quantity=3)
        self.assertEqual(self._stock(), 7)
        self.assertEqual(self.client.post(self._url(invoice_id, "void"), {}, format="json").status_code, 400)

        voided = self.client.post(self._url(invoice_id, "void"), {"reason": "Wrong customer"}, format="json")
        self.assertEqual(voided.status_code, 200, voided.content)
        self.assertEqual(voided.json()["status"], S.CANCELLED)
        self.assertEqual(voided.json()["void_reason"], "Wrong customer")
        self.assertEqual(self._stock(), 10)
        self.assertTrue(Invoice.objects.filter(pk=invoice_id).exists())  # never deleted (PRD §44)

    def test_an_invoice_with_payments_cannot_be_voided(self):
        invoice_id = self._confirmed(quantity=1)
        paid = self.client.post(f"/api/organizations/{dashed(self.org.pk)}/payments/",
                                {"invoice_id": dashed(invoice_id), "method": "cash", "amount": "50.00"},
                                format="json")
        self.assertEqual(paid.status_code, 201, paid.content)
        response = self.client.post(self._url(invoice_id, "void"), {"reason": "Paid by mistake"}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "INVOICE_HAS_PAYMENTS")

    def test_void_and_correct_opens_a_linked_draft(self):
        invoice_id = self._confirmed(quantity=2)
        response = self.client.post(self._url(invoice_id, "void-and-correct"),
                                    {"reason": "Wrong quantity", "lines": self._lines(1)}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        corrected = response.json()
        self.assertEqual(corrected["status"], S.DRAFT)
        self.assertEqual(corrected["replaces"]["id"].replace("-", ""), invoice_id.replace("-", ""))
        original = self.client.get(self._url(invoice_id)).json()
        self.assertEqual(original["status"], S.CANCELLED)
        self.assertEqual([c["id"] for c in original["corrections"]], [corrected["id"]])
        self.assertEqual(self._stock(), 10)  # the void put the 2 back; the draft holds none yet


class ArchiveListExportAuditTests(InvoiceAPITestBase):
    def test_only_settled_invoices_can_be_archived_and_brought_back(self):
        invoice_id = self._confirmed()
        refused = self.client.post(self._url(invoice_id, "archive"), {}, format="json")
        self.assertEqual(refused.status_code, 409)  # still owes money

        self.client.post(self._url(invoice_id, "void"), {"reason": "Cancelled order"}, format="json")
        archived = self.client.post(self._url(invoice_id, "archive"), {}, format="json")
        self.assertEqual(archived.status_code, 200, archived.content)
        self.assertTrue(archived.json()["is_archived"])
        ids = lambda scope: [r["id"].replace("-", "") for r in  # noqa: E731
                             self.client.get(self.base, {"archived": scope}).json()["results"]]
        self.assertNotIn(invoice_id.replace("-", ""), ids("active"))
        self.assertIn(invoice_id.replace("-", ""), ids("archived"))

        self.assertFalse(self.client.post(self._url(invoice_id, "unarchive"), {}, format="json").json()["is_archived"])

    def test_list_filters_summary_export_and_audit(self):
        draft_id = self._draft().json()["id"]
        confirmed_id = self._confirmed(quantity=1)

        drafts = self.client.get(self.base, {"status": "draft"}).json()["results"]
        self.assertEqual([r["id"].replace("-", "") for r in drafts], [draft_id.replace("-", "")])
        number = self.client.get(self._url(confirmed_id)).json()["invoice_number"]
        self.assertEqual(self.client.get(self.base, {"search": number}).json()["count"], 1)

        summary = self.client.get(f"{self.base}summary/")
        self.assertEqual(summary.status_code, 200, summary.content)
        self.assertGreaterEqual(summary.json()["count"], 1)

        export = self.client.get(f"{self.base}export/")
        self.assertEqual(export.status_code, 200)
        self.assertTrue(export["Content-Type"].startswith("text/csv"))
        self.assertIn(number, b"".join(export.streaming_content).decode())

        audit = self.client.get(self._url(confirmed_id, "audit"))
        self.assertEqual(audit.status_code, 200, audit.content)
        self.assertGreaterEqual(len(audit.json()["results"]), 1)

    def test_other_organizations_cannot_see_or_touch_invoices(self):
        invoice_id = self._draft().json()["id"]
        other_org = OrganizationFactory()
        stranger = UserFactory()
        Membership.objects.create(user=stranger, organization=other_org,
                                  role=seed_default_roles(other_org)["owner"], is_active=True)
        client = self._as(stranger)
        self.assertEqual(client.get(self._url(invoice_id)).status_code, 404)  # not a member here
        other_base = f"/api/organizations/{dashed(other_org.pk)}/invoices/{dashed(invoice_id)}/"
        self.assertEqual(client.get(other_base).status_code, 404)  # not in their organization
        self.assertEqual(client.post(f"{other_base}confirm/", {}, format="json").status_code, 404)


class AuditActionCatalogTests(TestCase):
    def test_every_audit_action_used_in_the_code_exists(self):
        # A missing one is an AttributeError (a 500) on the first request that records it, as
        # happened with INVOICE_UPDATED: every draft edit crashed.
        import pathlib
        import re

        from core.applications.notification.audit.action import AuditAction

        root = pathlib.Path(__file__).resolve().parents[3]  # core/
        used = set()
        for path in root.rglob("*.py"):
            used |= set(re.findall(r"AuditAction\.([A-Z_]+)", path.read_text(encoding="utf-8", errors="ignore")))
        self.assertEqual(sorted(name for name in used if not hasattr(AuditAction, name)), [])
