"""Product import from CSV / Excel: preview, import, duplicates, problems, permissions, limits."""

from __future__ import annotations

import io
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import Sum
from django.test import TestCase
from openpyxl import Workbook
from rest_framework.test import APIClient

from core.applications.inventory.models import Inventory
from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.inventory.tests.factories import StockLocationFactory
from core.applications.inventory.tests.factories import UserFactory
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.models import AuditLog
from core.applications.products.models import Brand
from core.applications.products.models import Category
from core.applications.products.models import Product
from core.applications.users.models import Membership
from core.applications.users.services import seed_default_roles

# What a Google Form response sheet looks like once downloaded: extra columns, question-style headings.
GOOGLE_FORM_CSV = (
    "Timestamp,Email Address,Product name,Price (NGN),Category,Brand,Quantity,Unit\n"
    "1/12/2026 10:01:00,a@b.ng,Peak Milk 400g,\"N2,500\",Beverages,Peak,24,pcs\n"
    "1/12/2026 10:02:00,a@b.ng,Golden Penny Spaghetti,₦950.00,Pasta,Golden Penny,40,Pieces\n"
    "1/12/2026 10:03:00,a@b.ng,Home delivery,1500,Services,,,\n"
)


def csv_file(text: str, name: str = "products.csv") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, text.encode("utf-8"), content_type="text/csv")


def xlsx_file(rows: list[list]) -> SimpleUploadedFile:
    workbook = Workbook()
    for row in rows:
        workbook.active.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return SimpleUploadedFile("products.xlsx", buffer.getvalue())


class ImportTestBase(TestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()  # import rate limits must not carry over between tests
        self.org = OrganizationFactory()
        self.roles = seed_default_roles(self.org)
        self.owner = self._member("owner")
        self.location = StockLocationFactory(warehouse__organization=self.org)
        self.warehouse = self.location.warehouse
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.url = f"/api/organizations/{self.org.pk}/products/import/"

    def _member(self, slug):
        user = UserFactory()
        Membership.objects.create(user=user, organization=self.org, role=self.roles[slug], is_active=True)
        return user

    def _post(self, upload, **options):
        data = {"file": upload, **{k: str(v).lower() if isinstance(v, bool) else v for k, v in options.items()}}
        return self.client.post(self.url, data, format="multipart")

    def _stock(self, product):
        return Inventory.objects.filter(product=product).aggregate(total=Sum("quantity"))["total"] or 0


class PreviewTests(ImportTestBase):
    def test_preview_matches_google_form_columns_and_saves_nothing(self):
        response = self._post(csv_file(GOOGLE_FORM_CSV), location=str(self.warehouse.pk))
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertTrue(body["dry_run"])
        self.assertEqual(body["summary"]["ready"], 3)
        self.assertEqual(body["summary"]["errors"], 0)
        self.assertEqual(body["columns"]["matched"]["Price (NGN)"], "price")
        self.assertEqual(set(body["columns"]["ignored"]), {"Timestamp", "Email Address"})
        self.assertEqual(sorted(body["summary"]["new_categories"]), ["Beverages", "Pasta", "Services"])
        self.assertFalse(Product.objects.filter(organization=self.org).exists())
        self.assertFalse(Category.objects.filter(organization=self.org, name="Pasta").exists())

    def test_row_problems_are_reported_per_field(self):
        text = (
            "Name,Selling price,Quantity,Type,Unit,SKU\n"
            ",500,,,,\n"                          # row 2: no name
            "Bread,,,,,\n"                        # row 3: no price
            "Rice,abc,,,,\n"                      # row 4: not a price
            "Beans,900,2.5,,,\n"                  # row 5: half a unit
            "Repairs,5000,3,service,,\n"          # row 6: a service has no stock
            "Oil,4000,,,gallon,\n"                # row 7: unknown unit
            "Consulting,9000,,service,,CON-1\n"   # row 8: a service has no SKU
            "Garri,1200,,,,\n"                    # row 9: fine
            "garri,1300,,,,\n"                    # row 10: same name as row 9
        )
        rows = {r["row"]: r for r in self._post(csv_file(text)).json()["rows"]}
        self.assertIn("name", rows[2]["errors"])
        self.assertEqual(rows[3]["errors"]["price"], "Set a selling price.")
        self.assertIn("isn't a price", rows[4]["errors"]["price"])
        self.assertIn("whole number", rows[5]["errors"]["quantity"])
        self.assertIn("no stock", rows[6]["errors"]["quantity"])
        self.assertIn("Unknown unit", rows[7]["errors"]["unit"])
        self.assertIn("no SKU", rows[8]["errors"]["sku"])
        self.assertEqual(rows[9]["status"], "ready")
        self.assertEqual(rows[10]["errors"]["name"], "Same name as row 9.")

    def test_missing_required_columns(self):
        body = self._post(csv_file("Item description,Colour\nA,Red\n")).json()
        self.assertEqual(body["problems"][0]["code"], "IMPORT_MISSING_COLUMNS")

    def test_opening_quantity_needs_a_branch(self):
        body = self._post(csv_file("Name,Price,Quantity\nSoap,300,10\n")).json()
        self.assertIn("branch", body["rows"][0]["errors"]["quantity"])

    def test_bad_files_are_refused_clearly(self):
        cases = [
            (SimpleUploadedFile("p.csv", b""), "VALIDATION_ERROR"),  # the upload check refuses empty files
            (SimpleUploadedFile("p.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest"), "IMPORT_FILE_INVALID"),
            (csv_file("Name,Price\n" + "".join(f"P{i},100\n" for i in range(501))), "IMPORT_TOO_MANY_ROWS"),
        ]
        for upload, code in cases:
            response = self._post(upload)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["code"], code)


class ImportTests(ImportTestBase):
    def test_import_creates_products_categories_brands_and_stock(self):
        response = self._post(csv_file(GOOGLE_FORM_CSV), dry_run=False, location=str(self.warehouse.pk))
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["summary"]["created"], 3)

        milk = Product.objects.get(organization=self.org, name="Peak Milk 400g")
        self.assertEqual(str(milk.customer_sale_price), "2500.00")
        self.assertEqual(milk.category.name, "Beverages")
        self.assertEqual(milk.brand.name, "Peak")
        self.assertTrue(milk.sku)  # generated, as when adding by hand
        self.assertEqual(self._stock(milk), 24)
        spaghetti = Product.objects.get(organization=self.org, name="Golden Penny Spaghetti")
        self.assertEqual(str(spaghetti.customer_sale_price), "950.00")
        # No Type column: everything is a physical product, as when adding by hand.
        self.assertEqual(Product.objects.get(organization=self.org, name="Home delivery").product_type, "physical")

        self.assertEqual(Brand.objects.filter(organization=self.org).count(), 2)
        self.assertTrue(AuditLog.objects.filter(action=AuditAction.PRODUCTS_IMPORTED, organization=self.org).exists())
        self.assertEqual(
            AuditLog.objects.filter(action=AuditAction.PRODUCT_CREATED, organization=self.org).count(), 3
        )

    def test_importing_the_same_file_twice_creates_nothing_new(self):
        self._post(csv_file(GOOGLE_FORM_CSV), dry_run=False, location=str(self.warehouse.pk))
        again = self._post(csv_file(GOOGLE_FORM_CSV), dry_run=False, location=str(self.warehouse.pk))
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json()["code"], "IMPORT_NOTHING_NEW")
        self.assertEqual(again.json()["summary"]["skipped"], 3)
        self.assertEqual(Product.objects.filter(organization=self.org).count(), 3)

    def test_a_file_with_problems_imports_nothing(self):
        text = "Name,Price\nSoap,300\nBread,\n"
        response = self._post(csv_file(text), dry_run=False)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "IMPORT_HAS_ERRORS")
        self.assertFalse(Product.objects.filter(organization=self.org).exists())

    def test_skip_invalid_imports_the_good_rows(self):
        text = "Name,Price\nSoap,300\nBread,\n"
        response = self._post(csv_file(text), dry_run=False, skip_invalid=True)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["summary"]["created"], 1)
        self.assertEqual(list(Product.objects.filter(organization=self.org).values_list("name", flat=True)), ["Soap"])

    def test_existing_categories_are_reused_and_new_ones_can_be_refused(self):
        Category.objects.create(organization=self.org, name="Beverages")
        text = "Name,Price,Category\nMalt,400,beverages\nChin chin,200,Snacks\n"
        rows = self._post(csv_file(text), create_missing=False).json()["rows"]
        self.assertEqual(rows[0]["status"], "ready")  # matched regardless of case
        self.assertIn("no category called 'Snacks'", rows[1]["errors"]["category"])

    def test_excel_file(self):
        upload = xlsx_file([
            ["Name", "Selling price", "Cost price", "Type"],
            ["Indomie Chicken", 250, 180.5, None],
            ["Delivery", 1500, None, "Service"],
        ])
        response = self._post(upload, dry_run=False)
        self.assertEqual(response.status_code, 201, response.content)
        noodles = Product.objects.get(organization=self.org, name="Indomie Chicken")
        self.assertEqual(str(noodles.customer_sale_price), "250.00")
        self.assertEqual(str(noodles.purchase_cost), "180.50")
        self.assertIsNone(Product.objects.get(organization=self.org, name="Delivery").sku)  # a service has no SKU

    def test_plan_limit_is_checked_before_anything_is_saved(self):
        with mock.patch("core.applications.products.importer.get_limit", return_value=1):
            response = self._post(csv_file("Name,Price\nA,1\nB,2\n"), dry_run=False)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["problems"][0]["code"], "PLAN_LIMIT_REACHED")
        self.assertFalse(Product.objects.filter(organization=self.org).exists())


class ImportAccessTests(ImportTestBase):
    def test_staff_without_create_product_cannot_import(self):
        self.client.force_authenticate(self._member("sales-representative"))
        self.assertEqual(self._post(csv_file("Name,Price\nA,1\n")).status_code, 403)

    def test_cost_column_needs_the_cost_permission(self):
        # Managers can create products but not set costs.
        self.client.force_authenticate(self._member("manager"))
        rows = self._post(csv_file("Name,Price,Cost price\nSoap,300,200\n")).json()["rows"]
        self.assertIn("permission", rows[0]["errors"]["cost"])

    def test_another_organizations_branch_is_refused(self):
        other = StockLocationFactory(warehouse__organization=OrganizationFactory()).warehouse
        response = self._post(csv_file("Name,Price,Quantity\nSoap,300,5\n"), location=str(other.pk))
        self.assertEqual(response.status_code, 404)

    def test_template_download(self):
        response = self.client.get(self.url + "template/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        header = response.content.decode().splitlines()[0]
        self.assertTrue(header.startswith("Name,Selling price,Cost price"))
