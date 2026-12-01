"""
Regression tests for the scalability review (Dec 2026): bugs that appeared with many tenants
or large volumes, and the per-request memo.
"""

from __future__ import annotations

from datetime import date
from unittest import mock

from django.db import IntegrityError
from django.db import transaction
from django.test import TestCase

from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.inventory.tests.factories import StockLocationFactory
from core.applications.inventory.tests.factories import UserFactory
from core.applications.purchase.models import Purchase
from core.applications.transactions.models import Transaction
from core.applications.users.models import Membership
from core.applications.users.models import RolePermission
from core.applications.users.services import has_org_permission
from core.applications.users.services import seed_default_roles
from core.applications.vendors.models import Vendor
from core.helper import request_memo
from core.helper.enums import PermissionCode
from core.helper.enums import TransactionTypeChoices
from core.helper.numbering import next_in_series


class TransactionIdTests(TestCase):
    def test_the_same_id_in_two_organizations_is_fine(self):
        # e.g. both organizations confirm their own invoice INV-000001: it used to be a database error.
        for org in (OrganizationFactory(), OrganizationFactory()):
            Transaction.objects.create(
                organization=org, transaction_id="INV-INV-000001", transaction_type=TransactionTypeChoices.SALE
            )
        self.assertEqual(Transaction.objects.filter(transaction_id="INV-INV-000001").count(), 2)

    def test_but_not_twice_in_one_organization(self):
        org = OrganizationFactory()
        Transaction.objects.create(organization=org, transaction_id="X-1", transaction_type=TransactionTypeChoices.SALE)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Transaction.objects.create(
                organization=org, transaction_id="X-1", transaction_type=TransactionTypeChoices.SALE
            )


class DocumentNumberTests(TestCase):
    def setUp(self):
        self.prefix = f"PO-{date.today().year}-"

    def _purchase(self, org, number=None):
        warehouse = StockLocationFactory(warehouse__organization=org).warehouse
        vendor = Vendor.objects.create(organization=org, company_name="Supplier")
        purchase = Purchase(organization=org, warehouse=warehouse, vendor=vendor)
        if number:
            purchase.purchase_number = number
        purchase.save()
        return purchase

    def test_numbers_keep_counting_past_9999(self):
        # Text order put ...9999 above ...10000, so every order after 9,999 got the same number and failed.
        org = OrganizationFactory()
        self._purchase(org, f"{self.prefix}9999")
        self.assertEqual(self._purchase(org).purchase_number, f"{self.prefix}10000")
        self.assertEqual(self._purchase(org).purchase_number, f"{self.prefix}10001")

    def test_each_organization_has_its_own_series(self):
        first, second = OrganizationFactory(), OrganizationFactory()
        self._purchase(first, f"{self.prefix}0041")
        self.assertEqual(self._purchase(second).purchase_number, f"{self.prefix}0001")
        self.assertEqual(self._purchase(first).purchase_number, f"{self.prefix}0042")

    def test_next_in_series_ignores_other_formats(self):
        org = OrganizationFactory()
        self._purchase(org, f"{self.prefix}0007")
        self._purchase(org, "PO-OLD-ABC")
        self.assertEqual(next_in_series(Purchase.objects.filter(organization=org), "purchase_number", self.prefix), 8)


class SaleIdTests(TestCase):
    def test_a_clashing_generated_sale_id_is_replaced(self):
        from core.applications.sales.services import sales as sales_service

        ids = iter(["SALE-TAKEN000", "SALE-FRESH001"])
        sale_model = sales_service.Sale
        created = []

        def fake_create(**kwargs):
            if kwargs["sale_id"] == "SALE-TAKEN000":
                raise IntegrityError("duplicate key value violates unique constraint")
            created.append(kwargs["sale_id"])
            return mock.Mock(sale_id=kwargs["sale_id"])

        with mock.patch.object(sales_service, "_new_sale_id", side_effect=lambda: next(ids)), \
                mock.patch.object(sale_model.objects, "create", side_effect=fake_create):
            data = {"sale_id": sales_service._new_sale_id()}
            sale = sales_service._create_sale_row(data, {}, generated_id=True)
        self.assertEqual(sale.sale_id, "SALE-FRESH001")

    def test_a_clashing_id_given_by_the_caller_is_an_error(self):
        from core.applications.sales.services import sales as sales_service

        with mock.patch.object(sales_service.Sale.objects, "create", side_effect=IntegrityError("dup")):
            with self.assertRaises(IntegrityError):
                sales_service._create_sale_row({"sale_id": "SALE-MINE"}, {}, generated_id=False)


class RequestMemoTests(TestCase):
    def setUp(self):
        self.org = OrganizationFactory()
        roles = seed_default_roles(self.org)
        self.role = roles["manager"]
        self.user = UserFactory()
        Membership.objects.create(user=self.user, organization=self.org, role=self.role, is_active=True)

    def _in_request(self):
        return request_memo._memo.set({})

    def test_answers_are_memoised_within_a_request(self):
        token = self._in_request()
        try:
            self.assertTrue(has_org_permission(self.user, self.org, PermissionCode.APPROVE_REQUESTS))
            with self.assertNumQueries(0):
                for _ in range(50):  # e.g. one check per row of a list page
                    has_org_permission(self.user, self.org, PermissionCode.APPROVE_REQUESTS)
        finally:
            request_memo._memo.reset(token)

    def test_a_permission_change_mid_request_is_seen(self):
        token = self._in_request()
        try:
            self.assertTrue(has_org_permission(self.user, self.org, PermissionCode.APPROVE_REQUESTS))
            RolePermission.objects.filter(
                role=self.role, permission__code=PermissionCode.APPROVE_REQUESTS
            ).delete()
            self.assertFalse(has_org_permission(self.user, self.org, PermissionCode.APPROVE_REQUESTS))
        finally:
            request_memo._memo.reset(token)

    def test_outside_a_request_nothing_is_memoised(self):
        has_org_permission(self.user, self.org, PermissionCode.APPROVE_REQUESTS)
        with self.assertNumQueries(1):
            has_org_permission(self.user, self.org, PermissionCode.APPROVE_REQUESTS)


class ReturnWithoutStorageAreaTests(TestCase):
    def test_returning_a_cart_sale_puts_stock_back_at_its_branch(self):
        # Cart checkouts record the branch (warehouse) but no storage area (location): a return used
        # to crash with AttributeError on sale.location.warehouse.
        import uuid
        from decimal import Decimal

        from django.db.models import Sum

        from core.applications.customers.models import Customer
        from core.applications.inventory.models import Inventory
        from core.applications.inventory.services import create_opening_stock
        from core.applications.inventory.tests.factories import ProductFactory
        from core.applications.sales.models import Sale
        from core.applications.sales.models import SaleItem
        from core.applications.sales.services import create_sale_return

        org = OrganizationFactory()
        owner = UserFactory()
        Membership.objects.create(user=owner, organization=org, role=seed_default_roles(org)["owner"], is_active=True)
        warehouse = StockLocationFactory(warehouse__organization=org).warehouse
        product = ProductFactory(organization=org)
        create_opening_stock(product, None, None, warehouse, 10, owner)
        sale = Sale.objects.create(
            sale_id=f"SALE-{uuid.uuid4().hex[:8]}", organization=org, warehouse=warehouse, location=None,
            customer=Customer.objects.create(organization=org, name="Ada"), sales_rep=owner,
            subtotal=Decimal("30.00"), total=Decimal("30.00"),
        )
        item = SaleItem.objects.create(sale=sale, product=product, product_name=product.name, quantity=2,
                                       unit_price=Decimal("15.00"))
        item = SaleItem.objects.get(pk=item.pk)  # as the API would load it (UUID form)
        before = Inventory.objects.filter(product=product).aggregate(t=Sum("quantity"))["t"]
        create_sale_return(
            {"original_sale": sale, "organization": org, "return_reason": "Wrong size",
             "items": [{"sale_item": item, "quantity": 1}]},
            actor=owner,
        )
        after = Inventory.objects.filter(product=product, warehouse=warehouse).aggregate(t=Sum("quantity"))["t"]
        self.assertEqual(after, before + 1)
