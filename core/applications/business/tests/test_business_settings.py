"""Business settings: each setting changes the workflow it belongs to."""

from __future__ import annotations

import uuid
from decimal import Decimal

from rest_framework.test import APIClient, APITestCase

from core.applications.approvals.models import ApprovalRequest, ApprovalStatus
from core.applications.business.models import BusinessSettings
from core.applications.customers.models import Customer
from core.applications.inventory.services import create_opening_stock
from core.applications.inventory.tests.factories import (
    OrganizationFactory,
    ProductFactory,
    StockLocationFactory,
    UserFactory,
)
from core.applications.invoice.models import Invoice
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.models import AuditLog
from core.applications.products.models import Product, ProductBulkDiscount
from core.applications.purchase.models import Purchase, PurchaseItem
from core.applications.users.models import Membership, Permission, Role
from core.applications.users.services import seed_default_roles
from core.applications.vendors.models import Vendor
from core.helper.enums import PermissionCode as P


class SettingsTestBase(APITestCase):
    def setUp(self):
        self.org = OrganizationFactory()
        plan = self.org.subscription.plan
        plan.max_locations = None
        plan.max_transactions_per_month = None
        plan.save(update_fields=["max_locations", "max_transactions_per_month"])
        self.roles = seed_default_roles(self.org)
        self.location = StockLocationFactory(warehouse__organization=self.org)
        self.branch = self.location.warehouse

        self.owner = self._member(self.roles["owner"])
        self.manager = self._member(self.roles["manager"])          # APPLY_DISCOUNT + APPROVE_REQUESTS
        self.rep = self._member(self.roles["sales-representative"])  # sells, no discounts
        self.cashier_role = Role.objects.create(organization=self.org, name="Cashier", slug="cashier")
        self.cashier_role.permissions.set(Permission.objects.filter(code__in=[
            P.VIEW_PRODUCTS, P.VIEW_CUSTOMERS, P.VIEW_SALES, P.CREATE_SALE, P.APPLY_DISCOUNT,
            P.VIEW_INVOICES, P.RECORD_PAYMENT,
        ]))
        self.cashier = self._member(self.cashier_role)

        self.product = ProductFactory(organization=self.org, customer_sale_price=Decimal("15000.00"),
                                      tax_rate=None)
        create_opening_stock(self.product, None, None, self.branch, 100, self.owner)
        self.customer = Customer.objects.create(organization=self.org, name="Emeka Hardware")
        self.org_url = f"/api/organizations/{uuid.UUID(str(self.org.id))}/"
        self.settings_url = f"{self.org_url}business-settings/"
        self.client = APIClient()

    def _member(self, role):
        user = UserFactory()
        Membership.objects.create(user=user, organization=self.org, role=role, is_active=True)
        return user

    def _as(self, user):
        self.client.force_authenticate(user)
        return self.client

    def _patch(self, user=None, **body):
        return self._as(user or self.owner).patch(self.settings_url, body, format="json")

    def _sell(self, user, quantity=2, **extra):  # 2 x NGN 15,000 = NGN 30,000
        return self._as(user).post(f"{self.org_url}sales/", {
            "customer": str(self.customer.pk), "location": str(self.location.pk),
            "items": [{"product": str(self.product.pk), "quantity": quantity}], **extra,
        }, format="json")


class SettingsEndpointTests(SettingsTestBase):
    def test_defaults_and_permissions(self):
        body = self._as(self.owner).get(self.settings_url).json()
        self.assertEqual(body["default_payment_terms_days"], 0)
        self.assertIsNone(body["max_discount_percent"])
        self.assertEqual(body["expiry_warning_days"], 30)
        self.assertTrue(body["auto_generate_sku"])
        self.assertIn("invoice", [row["document_type"] for row in body["document_numbering"]])
        self.assertIn({"value": "cash", "label": "Cash"}, body["available_payment_methods"])
        self.assertEqual(self._as(self.rep).get(self.settings_url).status_code, 403)
        self.assertEqual(self._patch(user=self.rep, receipt_message="x").status_code, 403)

    def test_change_settings_is_audited_and_expiry_days_drive_the_alert(self):
        response = self._patch(receipt_message="Goods sold can be returned within 7 days with a receipt.",
                               expiry_warning_days=60, max_discount_percent="10.00")
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["expiry_warning_days"], 60)
        self.assertEqual(body["max_discount_percent"], "10.00")
        log = AuditLog.objects.get(action=AuditAction.BUSINESS_SETTINGS_UPDATED)
        self.assertEqual(log.new_values["max_discount_percent"], "10.00")

        from core.applications.notification.events import BATCH_EXPIRY
        from core.applications.notification.preferences import setting_for
        self.assertEqual(setting_for(self.org, BATCH_EXPIRY).options["days_before_expiry"], 60)

    def test_payment_method_map_is_checked(self):
        owner_role = self.roles["owner"]
        self.assertEqual(self._patch(payment_methods_by_role={str(owner_role.pk): ["cash"]}).status_code, 400)
        rep_role = self.roles["sales-representative"]
        self.assertEqual(self._patch(payment_methods_by_role={str(rep_role.pk): ["bitcoin"]}).status_code, 400)
        ok = self._patch(payment_methods_by_role={str(rep_role.pk): ["cash", "pos"]})
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual(ok.json()["payment_methods_by_role"][0]["methods"], ["cash", "pos"])
        self.assertEqual(ok.json()["payment_methods_by_role"][0]["role_name"], rep_role.name)

    def test_numbering_follows_the_plan(self):
        from core.applications.invoice.services.documents import can_customize_numbering

        response = self._as(self.owner).patch(f"{self.settings_url}numbering/invoice/",
                                              {"prefix": "ADA-INV", "padding": 5}, format="json")
        if can_customize_numbering(self.org):
            self.assertEqual(response.status_code, 200, response.content)
            self.assertTrue(response.json()["next_preview"].startswith("ADA-INV"))
        else:
            self.assertEqual(response.status_code, 403, response.content)


class PaymentMethodPolicyTests(SettingsTestBase):
    def setUp(self):
        super().setUp()
        self._patch(payment_methods_by_role={str(self.roles["sales-representative"].pk): ["cash"]})

    def test_rep_limited_to_cash_at_checkout(self):
        transfer = self._sell(self.rep, payment={"method": "bank_transfer", "amount": "30000.00"})
        self.assertEqual(transfer.status_code, 403, transfer.content)
        self.assertEqual(transfer.json()["code"], "PAYMENT_METHOD_NOT_ALLOWED")
        cash = self._sell(self.rep, payment={"method": "cash", "amount": "30000.00"})
        self.assertEqual(cash.status_code, 201, cash.content)
        owner = self._sell(self.owner, payment={"method": "bank_transfer", "amount": "30000.00"})
        self.assertEqual(owner.status_code, 201, owner.content)

    def test_till_settings_tell_each_member_what_they_may_do(self):
        self._patch(max_discount_percent="10.00", receipt_message="No refund after 7 days.")
        rep = self._as(self.rep).get(f"{self.settings_url}till/")
        self.assertEqual(rep.status_code, 200, rep.content)
        self.assertEqual(rep.json()["payment_methods"], ["cash"])
        self.assertTrue(rep.json()["payment_methods_restricted"])
        self.assertFalse(rep.json()["can_apply_discount"])
        self.assertEqual(rep.json()["receipt_message"], "No refund after 7 days.")
        cashier = self._as(self.cashier).get(f"{self.settings_url}till/").json()
        self.assertEqual(cashier["max_discount_percent"], "10.00")
        self.assertFalse(cashier["payment_methods_restricted"])
        manager = self._as(self.manager).get(f"{self.settings_url}till/").json()
        self.assertIsNone(manager["max_discount_percent"])
        outsider = UserFactory()
        self.assertEqual(self._as(outsider).get(f"{self.settings_url}till/").status_code, 404)

    def test_rep_limited_when_recording_a_payment(self):
        sale = self._sell(self.owner).json()  # on credit
        invoice = Invoice.objects.get(sale_id=sale["id"])
        response = self._as(self.rep).post(f"{self.org_url}payments/", {
            "invoice_id": str(invoice.pk), "amount": "10000.00", "method": "pos"}, format="json")
        self.assertEqual(response.status_code, 403, response.content)
        response = self._as(self.rep).post(f"{self.org_url}payments/", {
            "invoice_id": str(invoice.pk), "amount": "10000.00", "method": "cash"}, format="json")
        self.assertEqual(response.status_code, 201, response.content)


class DiscountCapTests(SettingsTestBase):
    def setUp(self):
        super().setUp()
        self._patch(max_discount_percent="10.00")

    def test_cashier_within_cap_alone_above_cap_with_approval(self):
        within = self._sell(self.cashier, discount_amount="3000.00", payment={"method": "cash", "amount": "27000.00"})
        self.assertEqual(within.status_code, 201, within.content)

        over = self._sell(self.cashier, discount_amount="6000.00")
        self.assertEqual(over.status_code, 403, over.content)
        self.assertEqual(over.json()["code"], "DISCOUNT_NEEDS_APPROVAL")
        self.assertEqual(over.json()["context"]["percent"], "20.00")

        asked = self._as(self.cashier).post(f"{self.org_url}approvals/", {
            "action": "invoice.discount", "amount": "6000.00", "warehouse_id": str(self.branch.pk),
            "note": "Bulk buyer"}, format="json")
        self.assertEqual(asked.status_code, 201, asked.content)
        approval_id = asked.json()["id"]
        self.assertEqual(self._as(self.manager).post(f"{self.org_url}approvals/{approval_id}/approve/", {},
                                                     format="json").status_code, 200)
        sold = self._sell(self.cashier, discount_amount="6000.00", discount_approval_id=approval_id,
                          payment={"method": "cash", "amount": "24000.00"})
        self.assertEqual(sold.status_code, 201, sold.content)
        self.assertEqual(ApprovalRequest.objects.get(pk=approval_id).status, ApprovalStatus.USED)

    def test_managers_are_not_capped(self):
        response = self._sell(self.manager, discount_amount="9000.00")
        self.assertEqual(response.status_code, 201, response.content)

    def test_typed_line_discount_that_loses_to_bulk_does_not_block_a_sale_discount(self):
        ProductBulkDiscount.objects.create(product=self.product, min_quantity=2, discount_type="percent",
                                           discount_amount=Decimal("5"))
        response = self._as(self.owner).post(f"{self.org_url}sales/", {
            "customer": str(self.customer.pk), "location": str(self.location.pk),
            "discount_amount": "1000.00",
            "items": [{"product": str(self.product.pk), "quantity": 2, "discount": "500.00"}],
        }, format="json")
        self.assertEqual(response.status_code, 201, response.content)


class TaxCategoryTests(SettingsTestBase):
    def _category(self, **body):
        return self._as(self.owner).post(f"{self.org_url}tax-categories/", body, format="json")

    def test_category_rate_applies_and_follows_changes(self):
        vat = self._category(name="VAT 7.5%", tax_config="taxable", rate="7.50")
        self.assertEqual(vat.status_code, 201, vat.content)
        self.assertEqual(vat.json()["effective_rate"], "7.50")
        Product.objects.filter(pk=self.product.pk).update(tax_category_id=vat.json()["id"])

        first = self._sell(self.owner).json()
        self.assertEqual(Decimal(first["tax_amount"]), Decimal("2250.00"))

        changed = self._as(self.owner).patch(f"{self.org_url}tax-categories/{vat.json()['id']}/",
                                             {"rate": "10.00"}, format="json")
        self.assertEqual(changed.status_code, 200, changed.content)
        second = self._sell(self.owner).json()
        self.assertEqual(Decimal(second["tax_amount"]), Decimal("3000.00"))

        in_use = self._as(self.owner).delete(f"{self.org_url}tax-categories/{vat.json()['id']}/")
        self.assertEqual(in_use.status_code, 409)

    def test_exempt_category_and_product_form(self):
        exempt = self._category(name="Exempt (basic food)", tax_config="exempt").json()
        self.assertEqual(exempt["effective_rate"], "0.00")
        response = self._as(self.owner).post(f"{self.org_url}products/", {
            "name": "Rice 50kg", "customer_sale_price": "65000.00", "unit_of_measurement": "bag",
            "tax_category": exempt["id"]}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(uuid.UUID(response.json()["tax_category"]), uuid.UUID(exempt["id"]))
        self.assertEqual(self._as(self.rep).post(f"{self.org_url}tax-categories/", {"name": "x"},
                                                 format="json").status_code, 403)
        self.assertEqual(self._as(self.rep).get(f"{self.org_url}tax-categories/").status_code, 200)


class DefaultsTests(SettingsTestBase):
    def test_new_customers_get_default_terms_without_credit_permission(self):
        self._patch(default_payment_terms_days=30)
        response = self._as(self.rep).post(f"{self.org_url}customers/", {"name": "Bola Ventures"}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(Customer.objects.get(name="Bola Ventures").payment_terms_days, 30)

    def test_sku_prefix_auto_sku_and_minimum_stock(self):
        self._patch(sku_prefix="ada", default_minimum_stock_level=5)
        made = self._as(self.owner).post(f"{self.org_url}products/", {
            "name": "Cement 50kg", "customer_sale_price": "9500.00", "unit_of_measurement": "bag"}, format="json")
        self.assertEqual(made.status_code, 201, made.content)
        self.assertTrue(made.json()["sku"].startswith("ADA-"))
        self.assertEqual(made.json()["minimum_stock_level"], 5)

        self._patch(auto_generate_sku=False)
        bare = self._as(self.owner).post(f"{self.org_url}products/", {
            "name": "Sand (tipper)", "customer_sale_price": "120000.00", "unit_of_measurement": "bag"},
            format="json")
        self.assertEqual(bare.status_code, 201, bare.content)
        self.assertIsNone(bare.json()["sku"])

    def test_receiving_batch_goods_needs_expiry_when_switched_on(self):
        self._patch(receiving_requires_expiry=True)
        drug = ProductFactory(organization=self.org, track_batches=True)
        vendor = Vendor.objects.create(organization=self.org, company_name="Emzor Depot")
        purchase = Purchase.objects.create(organization=self.org, vendor=vendor, warehouse=self.branch,
                                           ordered_by=self.owner)
        item = PurchaseItem.objects.create(purchase=purchase, product=drug, quantity_ordered=10,
                                           purchase_cost=Decimal("500.00"))
        url = f"{self.org_url}purchases/{purchase.pk}/receive/"
        missing = self._as(self.owner).post(url, {"items_received": [
            {"item_id": str(item.pk), "quantity_received": 10, "batch_number": "EMZ-01"}]}, format="json")
        self.assertEqual(missing.status_code, 400, missing.content)
        ok = self._as(self.owner).post(url, {"items_received": [
            {"item_id": str(item.pk), "quantity_received": 10, "batch_number": "EMZ-01",
             "expiry_date": "2028-01-31"}]}, format="json")
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertTrue(BusinessSettings.objects.get(organization=self.org).receiving_requires_expiry)
