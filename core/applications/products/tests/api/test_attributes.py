"""Variant attributes (Size, Colour) with fixed options, and variants built from them."""

from __future__ import annotations

from django.test import TestCase
from rest_framework.test import APIClient

from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.inventory.tests.factories import UserFactory
from core.applications.products.models import ProductVariant
from core.applications.users.models import Membership
from core.applications.users.services import seed_default_roles


class AttributeTests(TestCase):
    def setUp(self):
        self.org = OrganizationFactory()
        roles = seed_default_roles(self.org)
        self.owner = UserFactory()
        Membership.objects.create(user=self.owner, organization=self.org, role=roles["owner"], is_active=True)
        self.rep = UserFactory()
        Membership.objects.create(user=self.rep, organization=self.org, role=roles["sales-representative"],
                                  is_active=True)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.attributes = f"/api/organizations/{self.org.pk}/attributes/"
        self.products = f"/api/organizations/{self.org.pk}/products/"
        size = self.client.post(self.attributes, {"name": "Size", "option_values": ["S", "M", "L"]},
                                format="json").json()
        colour = self.client.post(self.attributes, {"name": "Colour", "option_values": ["Red", "Blue"],
                                                    "sort_order": 1}, format="json").json()
        self.size = {o["value"]: o["id"] for o in size["options"]}
        self.colour = {o["value"]: o["id"] for o in colour["options"]}
        self.size_id = size["id"]

    def _product(self, variants):
        return self.client.post(self.products, {
            "name": "Polo shirt", "customer_sale_price": "8000.00", "variants": variants,
        }, format="json")

    def test_attributes_list_with_options_in_order(self):
        listed = self.client.get(self.attributes).json()
        self.assertEqual([a["name"] for a in listed], ["Size", "Colour"])
        self.assertEqual([o["value"] for o in listed[0]["options"]], ["S", "M", "L"])
        rep = APIClient()
        rep.force_authenticate(self.rep)
        self.assertEqual(rep.get(self.attributes).status_code, 200)  # VIEW_PRODUCTS
        self.assertEqual(rep.post(self.attributes, {"name": "Fit"}, format="json").status_code, 403)

    def test_names_and_values_are_unique_ignoring_case(self):
        self.assertEqual(self.client.post(self.attributes, {"name": "size"}, format="json").status_code, 400)
        url = f"{self.attributes}{self.size_id}/options/"
        self.assertEqual(self.client.post(url, {"value": "m"}, format="json").status_code, 400)
        added = self.client.post(url, {"value": "XL"}, format="json")
        self.assertEqual(added.status_code, 201, added.content)

    def test_variants_from_options_get_their_name(self):
        response = self._product([
            {"option_ids": [self.colour["Red"], self.size["L"]], "sku": "POLO-RL"},
            {"option_ids": [self.size["M"], self.colour["Blue"]], "sku": "POLO-BM"},
        ])
        self.assertEqual(response.status_code, 201, response.content)
        variants = {v["sku"]: v for v in response.json()["variants"]}
        self.assertEqual(variants["POLO-RL"]["name"], "L / Red")  # attribute order: Size, then Colour
        self.assertEqual([o["attribute"] for o in variants["POLO-RL"]["options"]], ["Size", "Colour"])

    def test_option_rules(self):
        two_sizes = self._product([{"option_ids": [self.size["S"], self.size["L"]]}])
        self.assertEqual(two_sizes.status_code, 400)
        self.assertIn("option_ids", str(two_sizes.content))

        other_org = OrganizationFactory()
        from core.applications.products.models import AttributeOption, ProductAttribute

        foreign = AttributeOption.objects.create(
            attribute=ProductAttribute.objects.create(organization=other_org, name="Size"), value="S"
        )
        self.assertEqual(self._product([{"option_ids": [str(foreign.pk)]}]).status_code, 400)

        same_twice = self._product([
            {"option_ids": [self.size["S"]], "sku": "A"},
            {"option_ids": [self.size["S"]], "sku": "B"},
        ])
        self.assertEqual(same_twice.status_code, 400)
        self.assertFalse(ProductVariant.objects.exists())

    def test_variant_endpoint_and_options_in_use_are_protected(self):
        product_id = self._product([]).json()["id"]
        url = f"{self.products}{product_id}/variants/"
        created = self.client.post(url, {"option_ids": [self.size["M"]]}, format="json")
        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual(created.json()["name"], "M")

        in_use = self.client.delete(f"{self.attributes}{self.size_id}/options/{self.size['M']}/")
        self.assertEqual(in_use.status_code, 409)
        self.assertEqual(in_use.json()["code"], "OPTION_IN_USE")
        self.assertEqual(self.client.delete(f"{self.attributes}{self.size_id}/").json()["code"], "ATTRIBUTE_IN_USE")
        self.assertEqual(self.client.delete(f"{self.attributes}{self.size_id}/options/{self.size['S']}/").status_code,
                         204)

    def test_variant_needs_a_name_or_options(self):
        product_id = self._product([]).json()["id"]
        response = self.client.post(f"{self.products}{product_id}/variants/", {"sku": "X"}, format="json")
        self.assertEqual(response.status_code, 400)
