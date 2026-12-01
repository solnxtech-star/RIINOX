"""Plan storage limit on uploads, and the custom-numbering feature being in the catalog."""

from __future__ import annotations

import io
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.test import override_settings
from PIL import Image

from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.inventory.tests.factories import ProductFactory
from core.applications.products.models import ProductImage
from core.applications.subscriptions.default import FEATURES
from core.applications.subscriptions.models import Feature
from core.applications.subscriptions.seeds import seed_features
from core.applications.subscriptions.services.entitlements import plan_has_feature
from core.applications.subscriptions.services.usage import BYTES_PER_MB
from core.applications.subscriptions.services.usage import get_usage
from core.applications.subscriptions.services.usage import usage_summary
from core.helper.custom_exceptions import BusinessRuleError
from core.helper.enums import FeatureCode
from core.helper.enums import UsageMetric

MEDIA_ROOT = tempfile.mkdtemp(prefix="riinox-storage-test-")


def png(kb: int) -> SimpleUploadedFile:
    """A real PNG padded to about `kb` kilobytes."""
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), (10, 120, 90)).save(buffer, format="PNG")
    data = buffer.getvalue()
    data += b"\0" * max(0, kb * 1024 - len(data))
    return SimpleUploadedFile("photo.png", data, content_type="image/png")


def counter_bytes(organization) -> int:
    from core.applications.subscriptions.models import UsageCounter

    row = UsageCounter.objects.filter(organization=organization, metric=UsageMetric.STORAGE_MB).first()
    return row.value if row else 0


@override_settings(MEDIA_ROOT=MEDIA_ROOT)
class StorageLimitTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.org = OrganizationFactory()
        self.plan = self.org.subscription.plan
        self.plan.storage_limit_mb = 1
        self.plan.save(update_fields=["storage_limit_mb"])
        self.product = ProductFactory(organization=self.org)

    # Bytes are counted after the upload commits (no lock during the upload), so each step runs
    # its on-commit callbacks, as a real request does.
    def _committed(self):
        return self.captureOnCommitCallbacks(execute=True)

    def test_uploads_are_counted_in_bytes_and_released_on_delete(self):
        with self._committed():
            image = ProductImage.objects.create(product=self.product, image=png(300))
        self.assertGreaterEqual(image.image_size, 300 * 1024)  # stored on the row
        used = counter_bytes(self.org)
        self.assertGreaterEqual(used, 300 * 1024)
        self.assertLess(used, 310 * 1024)
        self.assertEqual(get_usage(self.org, UsageMetric.STORAGE_MB), 1)  # shown in MB, rounded up
        self.assertEqual(usage_summary(self.org)["storage_mb"], {"used": 1, "limit": 1})

        with self._committed():
            image.delete()
        self.assertEqual(counter_bytes(self.org), 0)

    def test_upload_over_the_limit_is_refused_and_not_saved(self):
        with self._committed():
            ProductImage.objects.create(product=self.product, image=png(700))
        with self.assertRaises(BusinessRuleError) as caught:
            ProductImage.objects.create(product=self.product, image=png(400))  # 1.1 MB > 1 MB
        self.assertEqual(caught.exception.code, "PLAN_LIMIT_REACHED")
        self.assertEqual(ProductImage.objects.count(), 1)
        self.assertLess(counter_bytes(self.org), BYTES_PER_MB)

    def test_replacing_a_file_counts_only_the_new_one(self):
        with self._committed():
            image = ProductImage.objects.create(product=self.product, image=png(600))
        with self._committed():
            image.image = png(200)
            image.save()
        self.assertLess(counter_bytes(self.org), 210 * 1024)

    def test_unlimited_plan_never_blocks(self):
        self.plan.storage_limit_mb = None
        self.plan.save(update_fields=["storage_limit_mb"])
        for _ in range(3):
            ProductImage.objects.create(product=self.product, image=png(500))
        self.assertEqual(ProductImage.objects.count(), 3)

    def test_api_upload_over_limit_is_a_clean_403(self):
        from rest_framework.test import APIClient

        from core.applications.inventory.tests.factories import UserFactory
        from core.applications.users.models import Membership
        from core.applications.users.services import seed_default_roles

        owner = UserFactory()
        Membership.objects.create(user=owner, organization=self.org, role=seed_default_roles(self.org)["owner"])
        client = APIClient()
        client.force_authenticate(owner)
        with self._committed():
            ProductImage.objects.create(product=self.product, image=png(900))
        url = f"/api/organizations/{self.org.pk}/products/{self.product.pk}/images/"
        response = client.post(url, {"image": png(300)}, format="multipart")
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(response.json()["code"], "PLAN_LIMIT_REACHED")


class StoredSizeTests(TestCase):
    """Deletes release the size stored on the row: the file storage is never asked."""

    def setUp(self):
        self.org = OrganizationFactory()
        self.product = ProductFactory(organization=self.org)

    def test_delete_never_asks_the_storage_for_a_size(self):
        from unittest import mock

        with self.captureOnCommitCallbacks(execute=True):
            image = ProductImage.objects.create(product=self.product, image=png(200))
        with mock.patch("django.core.files.storage.FileSystemStorage.size", side_effect=AssertionError("network!")),                 self.captureOnCommitCallbacks(execute=True):
            image.delete()
        self.assertEqual(counter_bytes(self.org), 0)

    def test_a_rolled_back_upload_is_not_counted(self):
        from django.db import transaction

        with self.captureOnCommitCallbacks(execute=True):
            try:
                with transaction.atomic():
                    ProductImage.objects.create(product=self.product, image=png(200))
                    raise RuntimeError("the rest of the request failed")
            except RuntimeError:
                pass
        self.assertEqual(counter_bytes(self.org), 0)

    def test_backfill_fills_old_sizes_and_recounts(self):
        import io

        from django.core.management import call_command

        with self.captureOnCommitCallbacks(execute=True):
            image = ProductImage.objects.create(product=self.product, image=png(250))
        ProductImage.objects.filter(pk=image.pk).update(image_size=None)  # as before this release
        from core.applications.subscriptions.services.usage import set_usage

        set_usage(self.org, UsageMetric.STORAGE_MB, 1)  # drifted
        call_command("backfill_file_sizes", stdout=io.StringIO())
        image.refresh_from_db()
        self.assertGreaterEqual(image.image_size, 250 * 1024)
        self.assertEqual(counter_bytes(self.org), image.image_size)


class FeatureCatalogTests(TestCase):
    def test_custom_numbering_is_in_the_catalog_and_can_be_enabled(self):
        self.assertIn(FeatureCode.CUSTOM_DOCUMENT_NUMBERING, {spec.code for spec in FEATURES})
        seed_features()
        feature = Feature.objects.get(code="CUSTOM_DOCUMENT_NUMBERING")

        org = OrganizationFactory()
        self.assertFalse(plan_has_feature(org, "CUSTOM_DOCUMENT_NUMBERING"))
        from core.applications.subscriptions.models import PlanFeature

        # Ticking it on the plan in the admin applies at once (cache cleared on commit).
        with self.captureOnCommitCallbacks(execute=True):
            PlanFeature.objects.create(plan=org.subscription.plan, feature=feature, enabled=True)
        self.assertTrue(plan_has_feature(org, "CUSTOM_DOCUMENT_NUMBERING"))

    def test_raising_a_plan_limit_applies_at_once(self):
        from core.applications.subscriptions.services.entitlements import get_limit

        org = OrganizationFactory()
        plan = org.subscription.plan
        before = get_limit(org, UsageMetric.PRODUCTS)  # now cached
        with self.captureOnCommitCallbacks(execute=True):
            plan.max_products = (before or 0) + 500
            plan.save(update_fields=["max_products"])
        self.assertEqual(get_limit(org, UsageMetric.PRODUCTS), (before or 0) + 500)

    def test_moving_an_organization_to_another_plan_applies_at_once(self):
        from core.applications.subscriptions.models import Plan
        from core.applications.subscriptions.services.entitlements import get_limit

        org = OrganizationFactory()
        get_limit(org, UsageMetric.PRODUCTS)  # the current plan's limits are now cached
        bigger = Plan.objects.create(code="bigger-test", name="Bigger test plan", max_products=2000)
        subscription = org.subscription
        with self.captureOnCommitCallbacks(execute=True):
            subscription.plan = bigger  # e.g. changed in the Django admin
            subscription.save()
        self.assertEqual(get_limit(org, UsageMetric.PRODUCTS), 2000)
