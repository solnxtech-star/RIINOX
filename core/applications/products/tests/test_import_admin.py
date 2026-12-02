"""The Django admin pages for product photos and imports load."""

from django.test import TestCase

from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.inventory.tests.factories import ProductFactory
from core.applications.products.models import ProductImport
from core.applications.products.models import ProductImportImage
from core.applications.users.models import User


class ImportAdminTests(TestCase):
    def test_pages_load(self):
        org = OrganizationFactory()
        product = ProductFactory(organization=org)
        job = ProductImport.objects.create(organization=org, file_name="form.csv", status="completed")
        ProductImportImage.objects.create(job=job, product=product, row=2, url="https://example.com/a.png")
        self.client.force_login(User.objects.create_superuser(email="root@shop.ng", password="Pa55-word-long!"))
        for url in (
            "/admin/products/productimage/",
            "/admin/products/productimport/",
            f"/admin/products/productimport/{job.pk}/change/",
            "/admin/products/productimportimage/",
        ):
            self.assertEqual(self.client.get(url).status_code, 200, url)
