"""Products: main and other suppliers on create/edit, and who archived a product, when and why."""

from __future__ import annotations

from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.products.models import Product
from core.applications.products.tests.api.test_units import UnitsTestBase
from core.applications.vendors.models import Vendor


def _ids(rows):
    return [str(row["id"]).replace("-", "") for row in rows]


def _hex(obj):
    return str(obj.pk).replace("-", "")


class ProductSupplierTests(UnitsTestBase):
    def setUp(self):
        super().setUp()
        self.main = Vendor.objects.create(organization=self.org, company_name="Dangote Depot")
        self.second = Vendor.objects.create(organization=self.org, company_name="Apapa Traders")
        self.third = Vendor.objects.create(organization=self.org, company_name="Bode Wholesale")

    def _create(self, **extra):
        body = {"name": "Sugar", "customer_sale_price": "1500.00", "unit_of_measurement": "bag", **extra}
        return self.client.post(self.base, body, format="json")

    def test_create_saves_main_and_other_suppliers_and_reads_them_back(self):
        response = self._create(primary_supplier=str(self.main.pk), supplier_ids=[str(self.second.pk)])
        self.assertEqual(response.status_code, 201, response.content)
        body = self.client.get(f"{self.base}{response.json()['id']}/").json()

        self.assertEqual(str(body["primary_supplier"]).replace("-", ""), _hex(self.main))
        self.assertEqual(_ids(body["suppliers"]), [_hex(self.main), _hex(self.second)])  # main first
        self.assertEqual([s["is_primary"] for s in body["suppliers"]], [True, False])
        # The vendor side sees it too (Vendor.products_supplied).
        self.assertTrue(self.second.products_supplied.filter(name="Sugar").exists())

    def test_edit_replaces_others_only_when_sent(self):
        product_id = self._create(primary_supplier=str(self.main.pk),
                                  supplier_ids=[str(self.second.pk)]).json()["id"]
        url = f"{self.base}{product_id}/"

        kept = self.client.patch(url, {"name": "Sugar 50kg"}, format="json")
        self.assertEqual(kept.status_code, 200, kept.content)
        self.assertEqual(len(kept.json()["suppliers"]), 2)

        replaced = self.client.patch(url, {"supplier_ids": [str(self.third.pk)]}, format="json")
        self.assertEqual(replaced.status_code, 200, replaced.content)
        self.assertEqual(_ids(replaced.json()["suppliers"]), [_hex(self.main), _hex(self.third)])

        cleared = self.client.patch(url, {"primary_supplier": None, "supplier_ids": []}, format="json")
        self.assertEqual(cleared.json()["suppliers"], [])
        self.assertIsNone(cleared.json()["primary_supplier"])

    def test_list_filters_by_supplier(self):
        self._create(primary_supplier=str(self.main.pk))
        self._create(name="Salt", supplier_ids=[str(self.second.pk)])
        names = [p["name"] for p in self.client.get(f"{self.base}?supplier={self.second.pk}").json()["results"]]
        self.assertEqual(names, ["Salt"])

    def test_another_organizations_supplier_is_refused(self):
        stranger = Vendor.objects.create(organization=OrganizationFactory(), company_name="Elsewhere")
        refused = self._create(primary_supplier=str(stranger.pk))
        self.assertEqual(refused.status_code, 400)
        refused = self._create(supplier_ids=[str(stranger.pk)])
        self.assertEqual(refused.status_code, 400)
        self.assertFalse(Product.objects.filter(name="Sugar").exists())


class ProductArchiveDetailsTests(UnitsTestBase):
    def test_archive_records_who_when_why_and_restore_clears_it(self):
        product_id = self.client.post(self.base, {
            "name": "Old stock", "customer_sale_price": "100.00", "unit_of_measurement": "pcs",
        }, format="json").json()["id"]
        url = f"{self.base}{product_id}/"

        self.assertEqual(self.client.post(f"{url}archive/", {"reason": "No longer sold"}, format="json").status_code, 200)
        body = self.client.get(url).json()
        self.assertIsNotNone(body["archived_at"])
        self.assertEqual(body["archived_by"], self.owner.pk)
        self.assertTrue(body["archived_by_name"])
        self.assertEqual(body["archive_reason"], "No longer sold")

        # Archiving again keeps the first who/when/why.
        first_at = body["archived_at"]
        self.client.post(f"{url}archive/", {"reason": "Again"}, format="json")
        self.assertEqual(self.client.get(url).json()["archived_at"], first_at)

        self.assertEqual(self.client.post(f"{url}restore/").status_code, 200)
        body = self.client.get(url).json()
        self.assertIsNone(body["archived_at"])
        self.assertIsNone(body["archived_by"])
        self.assertEqual(body["archive_reason"], "")
