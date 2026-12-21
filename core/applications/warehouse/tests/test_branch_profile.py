"""Branch contact fields (phone, email, city, state, logo) and the business profile reading back what it saves."""

from __future__ import annotations

import io

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from rest_framework.test import APITestCase

from core.applications.inventory.tests.factories import OrganizationFactory, UserFactory, WarehouseFactory
from core.applications.users.models import Membership
from core.applications.users.services import seed_default_roles


def _png() -> SimpleUploadedFile:
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "green").save(buffer, format="PNG")
    return SimpleUploadedFile("logo.png", buffer.getvalue(), content_type="image/png")


class BranchProfileTests(APITestCase):
    def setUp(self):
        self.org = OrganizationFactory(country="NG")
        self.owner = UserFactory()
        Membership.objects.create(user=self.owner, organization=self.org,
                                  role=seed_default_roles(self.org)["owner"], is_active=True)
        self.branch = WarehouseFactory(organization=self.org)
        self.client.force_authenticate(self.owner)
        self.url = f"/api/organizations/{self.org.id}/warehouses/{self.branch.id}/"

    def test_contact_fields_save_and_phone_is_normalised(self):
        response = self.client.patch(self.url, {
            "phone": "08031234567", "email": "ikeja@shop.ng", "city": "Ikeja",
        }, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        body = self.client.get(self.url).json()
        self.assertEqual(body["phone"], "+2348031234567")
        self.assertEqual((body["email"], body["city"]), ("ikeja@shop.ng", "Ikeja"))

    def test_bad_phone_and_email_are_refused(self):
        self.assertEqual(self.client.patch(self.url, {"phone": "12"}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(self.url, {"email": "not-an-email"}, format="json").status_code, 400)

    def test_logo_upload(self):
        response = self.client.patch(self.url, {"logo": _png()}, format="multipart")
        self.assertEqual(response.status_code, 200, response.content)
        self.branch.refresh_from_db()
        self.assertTrue(self.branch.logo)
        self.assertGreater(self.branch.logo_size or 0, 0)


class OrganizationProfileReadbackTests(APITestCase):
    def setUp(self):
        self.org = OrganizationFactory(country="NG")
        self.owner = UserFactory()
        Membership.objects.create(user=self.owner, organization=self.org,
                                  role=seed_default_roles(self.org)["owner"], is_active=True)
        self.client.force_authenticate(self.owner)
        self.url = f"/api/organizations/{self.org.id}/"

    def test_saved_profile_fields_come_back(self):
        response = self.client.patch(self.url, {
            "tax_id": "12345678-0001", "postal_code": "100001",
            "header_text": "Thank you for your custom", "footer_text": "Goods sold are not returnable",
        }, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        for body in (response.json(), self.client.get(self.url).json()):
            self.assertEqual(body["tax_id"], "12345678-0001")
            self.assertEqual(body["postal_code"], "100001")
            self.assertEqual(body["header_text"], "Thank you for your custom")
            self.assertEqual(body["footer_text"], "Goods sold are not returnable")
            for field in ("invoice_template", "receipt_template", "quote_template", "credit_note_template"):
                self.assertIn(field, body)
