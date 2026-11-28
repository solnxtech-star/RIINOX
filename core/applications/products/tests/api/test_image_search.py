"""Search products by photo (products.image_search).

The API tests use the colour-histogram stand-in (settings.test). One test runs the real
ONNX model when its file is available locally, and is skipped otherwise (CI never
downloads it)."""

from __future__ import annotations

import io
import os
import shutil
import uuid
import tempfile
import unittest

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.test import override_settings
from PIL import Image
from rest_framework.test import APIClient

from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.inventory.tests.factories import UserFactory
from core.applications.products.image_search import DIMENSIONS
from core.applications.products.image_search import MODEL_VERSION
from core.applications.products.image_search import images_needing_index
from core.applications.products.models import Product
from core.applications.products.models import ProductImageEmbedding
from core.applications.users.models import Membership
from core.applications.users.services import seed_default_roles
from core.helper.enums import ProductStatusChoices

MEDIA_ROOT = tempfile.mkdtemp(prefix="riinox-image-search-")
REAL_MODEL = os.environ.get("IMAGE_SEARCH_TEST_MODEL", "")


def photo(colour, name="photo.png", size=(64, 64)):
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, format="PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


@override_settings(MEDIA_ROOT=MEDIA_ROOT)
class ImageSearchTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.org = OrganizationFactory()
        self.owner = UserFactory()
        Membership.objects.create(user=self.owner, organization=self.org,
                                  role=seed_default_roles(self.org)["owner"], is_active=True)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.base = f"/api/organizations/{self.org.pk}/products/"

    def _product_with_photo(self, name, colour):
        product_id = self.client.post(self.base, {"name": name, "customer_sale_price": "100.00"},
                                      format="json").json()["id"]
        with self.captureOnCommitCallbacks(execute=True):  # the upload's indexing job (Celery eager in tests)
            response = self.client.post(f"{self.base}{product_id}/images/", {"image": photo(colour)},
                                        format="multipart")
        self.assertEqual(response.status_code, 201, response.content)
        return str(uuid.UUID(product_id))  # one id format (responses may carry either)

    def _search(self, colour, **extra):
        return self.client.post(f"{self.base}search-by-image/", {"image": photo(colour), **extra},
                                format="multipart")

    def test_uploads_are_indexed_and_the_closest_product_comes_first(self):
        red = self._product_with_photo("Coca-Cola 50cl", (200, 20, 20))
        blue = self._product_with_photo("Pepsi 50cl", (20, 30, 200))
        self.assertEqual(ProductImageEmbedding.objects.filter(model_version=MODEL_VERSION).count(), 2)

        response = self._search((205, 25, 22))
        self.assertEqual(response.status_code, 200, response.content)
        results = response.json()["results"]
        self.assertEqual(results[0]["product"]["id"], red)
        self.assertGreater(results[0]["similarity"], results[-1]["similarity"])
        self.assertTrue(results[0]["matched_image_url"].startswith("http"))
        self.assertIn(blue, [r["product"]["id"] for r in results])

    def test_only_this_organizations_active_products(self):
        red = self._product_with_photo("Coca-Cola 50cl", (200, 20, 20))
        Product.objects.filter(pk=red).update(status=ProductStatusChoices.INACTIVE)
        self.assertEqual(self._search((200, 20, 20)).json()["results"], [])

        other_org = OrganizationFactory()
        other_owner = UserFactory()
        Membership.objects.create(user=other_owner, organization=other_org,
                                  role=seed_default_roles(other_org)["owner"], is_active=True)
        Product.objects.filter(pk=red).update(status=ProductStatusChoices.ACTIVE)
        outsider = APIClient()
        outsider.force_authenticate(other_owner)
        response = outsider.post(f"/api/organizations/{other_org.pk}/products/search-by-image/",
                                 {"image": photo((200, 20, 20))}, format="multipart")
        self.assertEqual(response.json()["results"], [])

    def test_bad_uploads_and_limits(self):
        fake = SimpleUploadedFile("x.png", b"not an image", content_type="image/png")
        response = self.client.post(f"{self.base}search-by-image/", {"image": fake}, format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._search((1, 2, 3), limit=50).status_code, 400)

    def test_backfill_finds_photos_without_a_vector(self):
        product_id = self._product_with_photo("Coca-Cola 50cl", (200, 20, 20))
        ProductImageEmbedding.objects.all().delete()
        self.assertEqual(len(images_needing_index()), 1)
        from django.core.management import call_command

        call_command("build_image_index", stdout=io.StringIO())
        self.assertEqual(str(uuid.UUID(str(ProductImageEmbedding.objects.get().product_id))), product_id)

    def test_without_a_worker_a_failed_index_never_breaks_the_upload(self):
        from unittest import mock

        product_id = self.client.post(self.base, {"name": "Malt", "customer_sale_price": "100.00"},
                                      format="json").json()["id"]
        with override_settings(CELERY_TASK_ALWAYS_EAGER=True), \
                mock.patch("core.applications.products.image_search.index_image", side_effect=OSError("storage down")), \
                self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f"{self.base}{product_id}/images/", {"image": photo((9, 9, 9))},
                                        format="multipart")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertFalse(ProductImageEmbedding.objects.exists())
        self.assertEqual(len(images_needing_index()), 1)  # picked up later by build_image_index

    def test_permission(self):
        stranger = APIClient()
        stranger.force_authenticate(UserFactory())
        self.assertIn(stranger.post(f"{self.base}search-by-image/", {"image": photo((1, 1, 1))},
                                    format="multipart").status_code, (403, 404))


@unittest.skipUnless(REAL_MODEL and os.path.exists(REAL_MODEL), "set IMAGE_SEARCH_TEST_MODEL to the downloaded .onnx")
class RealModelTests(TestCase):
    def test_onnx_model_makes_normalized_vectors_and_matches_the_same_object(self):
        import numpy as np

        with override_settings(IMAGE_SEARCH_MODEL_PATH=REAL_MODEL):
            from core.applications.products.image_search import OnnxEmbedder

            embedder = OnnxEmbedder()
            base = Image.new("RGB", (300, 300), (240, 240, 240))
            for x in range(80, 220):
                for y in range(60, 240):
                    base.putpixel((x, y), (200, 20, 20))
            shifted = base.rotate(8, fillcolor=(235, 235, 235)).resize((280, 300))
            other = Image.new("RGB", (300, 300), (20, 120, 30))
            vectors = embedder.embed([base, shifted, other])
        self.assertEqual(vectors.shape, (3, DIMENSIONS))
        self.assertTrue(np.allclose(np.linalg.norm(vectors, axis=1), 1.0, atol=1e-4))
        self.assertGreater(float(vectors[0] @ vectors[1]), float(vectors[0] @ vectors[2]))
