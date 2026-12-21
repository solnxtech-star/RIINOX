"""Opening stock by branch/variant/batch/storage area, the stock view, putting stock in a bin, batch corrections."""

from __future__ import annotations

from datetime import date

from core.applications.inventory.models import Inventory, InventoryLedgerEntry
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.models import AuditLog
from core.applications.products.models import Product, ProductBatch
from core.applications.products.tests.api.test_units import UnitsTestBase
from core.applications.users.models import Membership, Role
from core.applications.users.tests.factories import UserFactory
from core.applications.warehouse.models import StockLocation, Warehouse


def _hex(value) -> str:
    return str(value).replace("-", "")


class StockRowsTestBase(UnitsTestBase):
    def setUp(self):
        super().setUp()
        self.ikeja = Warehouse.objects.create(organization=self.org, name="Ikeja", code="IKJ", is_default=True)
        self.lekki = Warehouse.objects.create(organization=self.org, name="Lekki", code="LEK")
        self.shelf_a = StockLocation.objects.create(warehouse=self.ikeja, name="Aisle 1, Shelf A")
        self.shelf_b = StockLocation.objects.create(warehouse=self.ikeja, name="Aisle 2, Shelf B")
        self.lekki_bin = StockLocation.objects.create(warehouse=self.lekki, name="Bin 4")

    def _create(self, rows, **extra):
        body = {"name": "Paracetamol 500mg", "customer_sale_price": "800.00", "unit_of_measurement": "pack",
                "opening_stock_rows": rows, **extra}
        return self.client.post(self.base, body, format="json")

    def _row(self, warehouse, quantity, **extra):
        return {"warehouse_id": str(warehouse.pk), "quantity": quantity, **extra}


class OpeningStockRowTests(StockRowsTestBase):
    def test_rows_by_branch_batch_and_storage_area(self):
        response = self._create([
            self._row(self.ikeja, 30, batch_number="PCM-2401", expiry_date="2027-03-31",
                      location_id=str(self.shelf_a.pk)),
            self._row(self.lekki, 20, batch_number="PCM-2401"),
        ], track_batches=True)
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()

        product = Product.objects.get(pk=body["id"])
        self.assertEqual(product.opening_stock, 50)
        batch = ProductBatch.objects.get(product=product)
        self.assertEqual((batch.batch_number, batch.expiry_date), ("PCM-2401", date(2027, 3, 31)))
        self.assertEqual(InventoryLedgerEntry.objects.filter(product=product).count(), 2)

        rows = {row["branch"]["name"]: row for row in body["stock_rows"]}
        self.assertEqual(rows["Ikeja"]["quantity"], 30)
        self.assertEqual(rows["Ikeja"]["location"]["name"], "Aisle 1, Shelf A")
        self.assertEqual(rows["Ikeja"]["batch"]["expiry_date"], "2027-03-31")
        self.assertEqual(rows["Lekki"]["quantity"], 20)
        self.assertIsNone(rows["Lekki"]["location"])

    def test_rows_per_variant(self):
        response = self._create(
            [self._row(self.ikeja, 12, variant_sku="TS-RED-L"), self._row(self.ikeja, 8, variant_sku="TS-BLU-M")],
            name="T-shirt",
            variants=[{"name": "Red / L", "sku": "TS-RED-L"}, {"name": "Blue / M", "sku": "TS-BLU-M"}],
        )
        self.assertEqual(response.status_code, 201, response.content)
        quantities = {row["variant"]["sku"]: row["quantity"] for row in response.json()["stock_rows"]}
        self.assertEqual(quantities, {"TS-RED-L": 12, "TS-BLU-M": 8})

    def test_rules(self):
        variants = [{"name": "Red / L", "sku": "TS-RED-L"}]
        closed_bin = StockLocation.objects.create(warehouse=self.ikeja, name="Old cage", is_active=False)
        cases = {
            "inactive bin": self._create([self._row(self.ikeja, 5, location_id=str(closed_bin.pk))], name="Pipe"),
            "variant missing": self._create([self._row(self.ikeja, 5)], name="Cap", variants=variants),
            "unknown variant": self._create([self._row(self.ikeja, 5, variant_sku="NOPE")], name="Hat",
                                            variants=variants),
            "batch required": self._create([self._row(self.ikeja, 5)], name="Syrup", track_batches=True),
            "bin in other branch": self._create([self._row(self.ikeja, 5, location_id=str(self.lekki_bin.pk))],
                                                name="Gloves"),
            "duplicate row": self._create([self._row(self.ikeja, 5), self._row(self.ikeja, 2)], name="Tape"),
            "both ways": self._create([self._row(self.ikeja, 5)], name="Nails", quantity_in_stock=3,
                                      warehouse_id=str(self.ikeja.pk)),
        }
        for label, response in cases.items():
            self.assertEqual(response.status_code, 400, f"{label}: {response.content}")
        self.assertFalse(Product.objects.filter(organization=self.org).exists())  # nothing half-saved

    def test_old_single_quantity_still_works(self):
        response = self.client.post(self.base, {
            "name": "Rice 50kg", "customer_sale_price": "65000.00", "unit_of_measurement": "bag",
            "quantity_in_stock": 10, "warehouse_id": str(self.ikeja.pk),
        }, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual([row["quantity"] for row in response.json()["stock_rows"]], [10])


class StockViewAndPlacementTests(StockRowsTestBase):
    def setUp(self):
        super().setUp()
        body = self._create([
            self._row(self.ikeja, 30, batch_number="PCM-2401", expiry_date="2027-03-31"),
            self._row(self.lekki, 20, batch_number="PCM-2402"),
        ], track_batches=True).json()
        self.product_id = body["id"]
        self.url = f"{self.base}{self.product_id}/"

    def _ikeja_row(self):
        return Inventory.objects.get(product_id=self.product_id, warehouse=self.ikeja)

    def test_stock_view(self):
        body = self.client.get(f"{self.url}stock/").json()
        self.assertEqual(body["total"], 50)
        self.assertEqual({row["batch"]["batch_number"] for row in body["rows"]}, {"PCM-2401", "PCM-2402"})

        one_branch = self.client.get(f"{self.url}stock/?warehouse={self.lekki.pk}").json()
        self.assertEqual(one_branch["total"], 20)
        self.assertEqual(self.client.get(f"{self.url}stock/?warehouse=lekki").status_code, 400)

    def test_put_stock_in_a_bin_and_take_it_out(self):
        row = self._ikeja_row()
        response = self.client.post(f"{self.url}stock/place/",
                                    {"inventory_id": str(row.pk), "location_id": str(self.shelf_b.pk)}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["location"]["name"], "Aisle 2, Shelf B")
        self.assertEqual(response.json()["quantity"], 30)  # quantities never change here
        self.assertTrue(AuditLog.objects.filter(action=AuditAction.INVENTORY_STOCK_PLACED).exists())

        out = self.client.post(f"{self.url}stock/place/", {"inventory_id": str(row.pk), "location_id": None},
                               format="json")
        self.assertEqual(out.status_code, 200, out.content)
        self.assertIsNone(out.json()["location"])

        other_branch = self.client.post(f"{self.url}stock/place/",
                                        {"inventory_id": str(row.pk), "location_id": str(self.lekki_bin.pk)},
                                        format="json")
        self.assertEqual(other_branch.status_code, 400, other_branch.content)

    def test_placing_needs_transfer_stock(self):
        rep = UserFactory()
        Membership.objects.create(user=rep, organization=self.org, is_active=True,
                                  role=Role.objects.get(organization=self.org, slug="sales-representative"))
        self.client.force_authenticate(rep)
        response = self.client.post(f"{self.url}stock/place/",
                                    {"inventory_id": str(self._ikeja_row().pk), "location_id": str(self.shelf_a.pk)},
                                    format="json")
        self.assertEqual(response.status_code, 403, response.content)


class BatchCorrectionTests(StockRowsTestBase):
    def setUp(self):
        super().setUp()
        body = self._create([
            self._row(self.ikeja, 30, batch_number="PCM-2401", expiry_date="2027-03-31"),
            self._row(self.lekki, 20, batch_number="PCM-2402"),
        ], track_batches=True).json()
        self.product_id = body["id"]
        self.batch = ProductBatch.objects.get(product_id=self.product_id, batch_number="PCM-2401")
        self.url = f"{self.base}{self.product_id}/batches/{self.batch.pk}/"

    def test_fix_the_expiry_date(self):
        response = self.client.patch(self.url, {"expiry_date": "2027-09-30"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.expiry_date, date(2027, 9, 30))
        log = AuditLog.objects.get(action=AuditAction.PRODUCT_BATCH_CORRECTED)
        self.assertEqual(log.previous_values, {"expiry_date": "2027-03-31"})
        self.assertEqual(log.new_values, {"expiry_date": "2027-09-30"})
        # Stock is untouched.
        self.assertEqual(Inventory.objects.get(batch=self.batch).quantity, 30)

    def test_batch_number_rules(self):
        self.assertEqual(self.client.patch(self.url, {"batch_number": "PCM-2402"}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(self.url, {"batch_number": "  "}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(self.url, {"cost_price": "5.00"}, format="json").status_code, 400)
        renamed = self.client.patch(self.url, {"batch_number": "PCM-2401A"}, format="json")
        self.assertEqual(renamed.status_code, 200, renamed.content)
        self.assertEqual(renamed.json()["batch_number"], "PCM-2401A")

    def test_unknown_batch(self):
        response = self.client.patch(f"{self.base}{self.product_id}/batches/00000000-0000-0000-0000-000000000000/",
                                     {"expiry_date": None}, format="json")
        self.assertEqual(response.status_code, 404, response.content)
