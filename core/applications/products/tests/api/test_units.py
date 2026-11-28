"""Unit groups and conversions (GET /api/units/, product unit_conversions) and converted-unit prices."""

from __future__ import annotations

from django.test import TestCase
from rest_framework.test import APIClient

from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.inventory.tests.factories import UserFactory
from core.applications.products.models import Product
from core.applications.users.models import Membership
from core.applications.users.services import seed_default_roles


class UnitsTestBase(TestCase):
    def setUp(self):
        self.org = OrganizationFactory()
        self.owner = UserFactory()
        Membership.objects.create(user=self.owner, organization=self.org,
                                  role=seed_default_roles(self.org)["owner"], is_active=True)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.base = f"/api/organizations/{self.org.pk}/products/"

    def _create(self, unit, conversions, price="100.00", name="Palm oil"):
        return self.client.post(self.base, {
            "name": name, "customer_sale_price": price, "unit_of_measurement": unit,
            "unit_conversions": conversions,
        }, format="json")


class UnitCatalogTests(UnitsTestBase):
    def test_catalog_lists_kinds_and_allowed_conversions(self):
        catalog = {u["value"]: u for u in self.client.get("/api/units/").json()}
        self.assertEqual(catalog["l"]["kind"], "volume")

        ml_targets = {t["unit"]: t["fixed_multiplier"] for t in catalog["ml"]["converts_to"]}
        self.assertEqual(ml_targets["l"], "1000")
        self.assertIn("carton", ml_targets)
        self.assertNotIn("kg", ml_targets)

        litre_targets = {t["unit"] for t in catalog["l"]["converts_to"]}
        self.assertNotIn("ml", litre_targets)  # smaller than the base unit
        self.assertNotIn("kg", litre_targets)
        self.assertEqual({t["unit"]: t["fixed_multiplier"] for t in catalog["pcs"]["converts_to"]}["dozen"], "12")

    def test_catalog_needs_login(self):
        self.assertEqual(APIClient().get("/api/units/").status_code, 401)


class ConversionRuleTests(UnitsTestBase):
    def test_fixed_factor_is_filled_in_and_priced_automatically(self):
        response = self._create("ml", [{"unit_name": "l"}], price="2.50")
        self.assertEqual(response.status_code, 201, response.content)
        conversion = response.json()["unit_conversions"][0]
        self.assertEqual(conversion["multiplier"], "1000.000")
        self.assertEqual(conversion["effective_price"], "2500.00")
        self.assertFalse(conversion["price_is_custom"])

    def test_packaging_needs_a_multiplier_and_custom_price_wins(self):
        self.assertEqual(self._create("pcs", [{"unit_name": "carton"}]).status_code, 400)
        response = self._create("pcs", [
            {"unit_name": "carton", "multiplier": "12"},
            {"unit_name": "pack", "multiplier": "6", "price_override": "550.00"},
        ], name="Coca-Cola 50cl")
        self.assertEqual(response.status_code, 201, response.content)
        by_unit = {c["unit_name"]: c for c in response.json()["unit_conversions"]}
        self.assertEqual(by_unit["carton"]["effective_price"], "1200.00")
        self.assertEqual(by_unit["pack"]["effective_price"], "550.00")
        self.assertTrue(by_unit["pack"]["price_is_custom"])

    def test_mismatched_smaller_and_wrong_factor_are_refused(self):
        cases = {
            "litre product sold by kg": ("l", [{"unit_name": "kg", "multiplier": "1"}]),
            "smaller than base": ("l", [{"unit_name": "ml", "multiplier": "0.001"}]),
            "wrong fixed factor": ("g", [{"unit_name": "kg", "multiplier": "500"}]),
            "same as base": ("pcs", [{"unit_name": "pcs", "multiplier": "1"}]),
            "packaging below one": ("pcs", [{"unit_name": "box", "multiplier": "0.5"}]),
        }
        for label, (unit, conversions) in cases.items():
            response = self._create(unit, conversions)
            self.assertEqual(response.status_code, 400, label)
            self.assertIn("unit_conversions", response.json()["errors"], label)
        self.assertFalse(Product.objects.exists())

    def test_changing_the_base_unit_must_keep_conversions_valid(self):
        product_id = self._create("ml", [{"unit_name": "l"}]).json()["id"]
        url = f"{self.base}{product_id}/"
        refused = self.client.patch(url, {"unit_of_measurement": "g"}, format="json")
        self.assertEqual(refused.status_code, 400)
        self.assertIn("unit_of_measurement", refused.json()["errors"])

        ok = self.client.patch(url, {"unit_of_measurement": "g", "unit_conversions": [{"unit_name": "kg"}]},
                               format="json")
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual(ok.json()["unit_conversions"][0]["multiplier"], "1000.000")

    def test_sale_charges_the_same_converted_price_the_form_shows(self):
        from core.applications.sales.services.sales import catalog_unit_price

        product_id = self._create("pcs", [{"unit_name": "carton", "multiplier": "12"}], name="Malt").json()["id"]
        product = Product.objects.prefetch_related("unit_conversions").get(pk=product_id)
        shown = product.unit_conversions.all()[0].effective_price
        self.assertEqual(catalog_unit_price(product, "carton", shown / product.customer_sale_price), shown)
