"""The closed list of units: every unit has a kind, new fixed factors, and "Other" is retired."""

from __future__ import annotations

from core.applications.products.importer import _lookup_unit
from core.applications.products.models import Product
from core.applications.products.tests.api.test_units import UnitsTestBase
from core.applications.products.units import RETIRED_UNITS, UNIT_KINDS, UnitKind
from core.helper.enums import UnitOfMeasureChoices


class FullUnitListTests(UnitsTestBase):
    def test_every_unit_has_a_kind_and_fits_the_column(self):
        for value in UnitOfMeasureChoices.values:
            self.assertIn(value, UNIT_KINDS, value)
            self.assertLessEqual(len(value), 10, value)

    def test_catalog_offers_the_full_list_without_other(self):
        catalog = {u["value"]: u for u in self.client.get("/api/units/").json()}
        self.assertNotIn("other", catalog)
        for unit in ("yd", "sqm", "bag", "crate", "mudu", "derica", "hr", "tonne", "m3"):
            self.assertIn(unit, catalog, unit)
        self.assertEqual(len(catalog), len(UnitOfMeasureChoices.values) - len(RETIRED_UNITS))
        for entry in catalog.values():
            self.assertNotIn("other", {t["unit"] for t in entry["converts_to"]})

    def test_new_fixed_factors(self):
        catalog = {u["value"]: u for u in self.client.get("/api/units/").json()}

        def factor(base, unit):
            return {t["unit"]: t["fixed_multiplier"] for t in catalog[base]["converts_to"]}[unit]

        self.assertEqual(factor("ft", "yd"), "3")
        self.assertEqual(factor("kg", "tonne"), "1000")
        self.assertEqual(factor("cl", "l"), "100")
        self.assertEqual(factor("hr", "day"), "24")
        self.assertIsNone(factor("pcs", "crate"))  # packaging: typed in

    def test_market_measures_hold_anything(self):
        response = self._create("derica", [{"unit_name": "mudu", "multiplier": "4"},
                                           {"unit_name": "bag", "multiplier": "160"}], name="Rice")
        self.assertEqual(response.status_code, 201, response.content)

    def test_fabric_by_the_yard_from_inches(self):
        response = self._create("in", [{"unit_name": "yd"}], name="Ankara")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["unit_conversions"][0]["multiplier"], "36.000")

    def test_other_is_refused_on_new_products_and_conversions(self):
        refused = self._create("other", [])
        self.assertEqual(refused.status_code, 400)
        self.assertIn("unit_of_measurement", refused.json()["errors"])

        refused = self._create("pcs", [{"unit_name": "other", "multiplier": "5"}])
        self.assertEqual(refused.status_code, 400)
        self.assertIn("unit_conversions", refused.json()["errors"])
        self.assertFalse(Product.objects.exists())

    def test_older_product_on_other_can_still_be_edited(self):
        product_id = self._create("pcs", [], name="Old item").json()["id"]
        Product.objects.filter(pk=product_id).update(unit_of_measurement="other")
        url = f"{self.base}{product_id}/"

        renamed = self.client.patch(url, {"name": "Old item renamed", "unit_of_measurement": "other"},
                                    format="json")
        self.assertEqual(renamed.status_code, 200, renamed.content)

        moved = self.client.patch(url, {"unit_of_measurement": "bag"}, format="json")
        self.assertEqual(moved.status_code, 200, moved.content)
        back = self.client.patch(url, {"unit_of_measurement": "other"}, format="json")
        self.assertEqual(back.status_code, 400)

    def test_multiplier_too_large_for_the_column_is_refused(self):
        response = self._create("pcs", [{"unit_name": "pallet", "multiplier": "10000000"}])
        self.assertEqual(response.status_code, 400)
        self.assertIn("unit_conversions", response.json()["errors"])


class ImportUnitAliasTests(UnitsTestBase):
    def test_plurals_and_common_spellings(self):
        cases = {
            "bags": "bag", "crates": "crate", "boxes": "box", "yards": "yd", "feet": "ft",
            "sq ft": "sqft", "square metre": "sqm", "tons": "tonne", "paint bucket": "paint",
            "derica": "derica", "pieces": "pcs", "kgs": "kg",
        }
        for text, expected in cases.items():
            self.assertEqual(_lookup_unit(text), expected, text)

    def test_other_is_not_importable(self):
        self.assertIsNone(_lookup_unit("other"))
        self.assertIs(UNIT_KINDS["other"], UnitKind.OTHER)
