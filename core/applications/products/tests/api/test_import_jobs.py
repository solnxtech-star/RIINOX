"""
Product import jobs and photos: history, photo links (Google Drive), the safety checks on
fetching them, the no-worker batch flow, and the background-worker flow (BACKGROUND_WORKER_ENABLED).
"""

from __future__ import annotations

import io
import socket
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.test import override_settings
from PIL import Image
from rest_framework.test import APIClient

from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.inventory.tests.factories import StockLocationFactory
from core.applications.inventory.tests.factories import UserFactory
from core.applications.notification.models import Notification
from core.applications.products import import_images
from core.applications.products.checks import background_worker_settings
from core.applications.products.import_images import ImageFetchError
from core.applications.products.importer import _compact
from core.applications.products.importer import match_columns
from core.applications.products.importer import run_job
from core.applications.products.models import Product
from core.applications.products.models import ProductImage
from core.applications.products.models import ProductImport
from core.applications.products.models import ProductImportImage
from core.applications.users.models import Membership
from core.applications.users.services import seed_default_roles

DRIVE_A = "https://drive.google.com/open?id=1AbCdEfGhIjKlMnOp"
DRIVE_B = "https://drive.google.com/file/d/1QrStUvWxYz012345/view?usp=sharing"
SHEET = (
    "Timestamp,Email Address,Product name,Price,Upload a clear photo of the product\n"
    f"1/12/2026,a@b.ng,Peak Milk,2500,\"{DRIVE_A}, {DRIVE_B}\"\n"
    "1/12/2026,a@b.ng,Bread,1200,http://insecure.example/bread.jpg\n"
)


def png_bytes(colour=(200, 30, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), colour).save(buffer, format="PNG")
    return buffer.getvalue()


def sheet(text: str = SHEET) -> SimpleUploadedFile:
    return SimpleUploadedFile("form.csv", text.encode(), content_type="text/csv")


class ImportJobBase(TestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()  # import rate limits must not carry over between tests
        self.org = OrganizationFactory()
        self.roles = seed_default_roles(self.org)
        self.owner = self._member("owner")
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.base = f"/api/organizations/{self.org.pk}/products/"

    def _member(self, slug):
        user = UserFactory()
        Membership.objects.create(user=user, organization=self.org, role=self.roles[slug], is_active=True)
        return user

    def _import(self, text=SHEET, **options):
        data = {"file": sheet(text), "dry_run": "false", **options}
        return self.client.post(self.base + "import/", data, format="multipart")

    def _process(self, import_id):
        return self.client.post(f"{self.base}imports/{import_id}/process-images/")


# --------------------------------------------------------------------------- #
# Links and fetching
# --------------------------------------------------------------------------- #
class LinkTests(TestCase):
    def test_google_drive_links_become_direct_downloads(self):
        for link in (DRIVE_A, DRIVE_B, "https://drive.google.com/uc?id=1AbCdEfGhIjKlMnOp&export=view"):
            self.assertTrue(import_images.normalise_link(link).startswith("https://drive.google.com/uc?export=download&id="))

    def test_only_secure_links(self):
        with self.assertRaises(ImageFetchError):
            import_images.normalise_link("http://example.com/a.jpg")
        with self.assertRaises(ImageFetchError):
            import_images.normalise_link("file:///etc/passwd")

    def test_several_links_in_one_cell(self):
        self.assertEqual(len(import_images.split_links(f"{DRIVE_A}, {DRIVE_B}")), 2)

    @override_settings(PRODUCT_IMPORT_IMAGE_ALLOWED_HOSTS=["drive.google.com"])
    def test_allow_list(self):
        import_images.normalise_link(DRIVE_A)
        with self.assertRaises(ImageFetchError):
            import_images.normalise_link("https://evil.example/a.jpg")

    def test_private_addresses_are_refused(self):
        for address in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1"):
            family = socket.AF_INET6 if ":" in address else socket.AF_INET
            with mock.patch("socket.getaddrinfo", return_value=[(family, 1, 6, "", (address, 443))]):
                with self.assertRaises(ImageFetchError, msg=address):
                    import_images._check_public_host("photos.example")
        with mock.patch("socket.getaddrinfo", return_value=[(socket.AF_INET, 1, 6, "", ("8.8.8.8", 443))]):
            import_images._check_public_host("photos.example")  # public: fine

    def test_only_real_images_are_accepted(self):
        self.assertEqual(import_images.check_image(png_bytes()), "png")
        with self.assertRaises(ImageFetchError):
            import_images.check_image(b"<html>Sign in to Google</html>")


class _FakeResponse:
    def __init__(self, status=200, headers=None, body=b""):
        self.status_code = status
        self.headers = headers or {}
        self._body = body
        self.is_redirect = status in (301, 302, 303, 307, 308)

    def iter_content(self, size):
        yield self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@mock.patch("core.applications.products.import_images._check_public_host")
class DownloadTests(TestCase):
    def _get(self, *responses):
        return mock.patch("requests.Session.get", side_effect=list(responses))

    def test_downloads_an_image(self, _public):
        with self._get(_FakeResponse(headers={"Content-Type": "image/png"}, body=png_bytes())):
            self.assertEqual(import_images.check_image(import_images.download("https://x.example/a.png")), "png")

    def test_redirects_are_checked_again(self, public):
        redirect = _FakeResponse(302, {"Location": "http://169.254.169.254/latest/meta-data"})
        with self._get(redirect), self.assertRaises(ImageFetchError):
            import_images.download("https://x.example/a.png")

    def test_private_drive_file_says_how_to_fix_it(self, _public):
        with self._get(_FakeResponse(headers={"Content-Type": "text/html; charset=utf-8"}, body=b"<html>")):
            with self.assertRaises(ImageFetchError) as caught:
                import_images.download(import_images.normalise_link(DRIVE_A))
        self.assertIn("Anyone with the link", caught.exception.message)
        self.assertFalse(caught.exception.temporary)

    @override_settings(PRODUCT_IMPORT_IMAGE_MAX_MB=1)
    def test_too_large(self, _public):
        with self._get(_FakeResponse(headers={"Content-Type": "image/jpeg", "Content-Length": str(5 * 1024 * 1024)})):
            with self.assertRaises(ImageFetchError):
                import_images.download("https://x.example/big.jpg")

    def test_busy_site_is_temporary(self, _public):
        with self._get(_FakeResponse(503)), self.assertRaises(ImageFetchError) as caught:
            import_images.download("https://x.example/a.png")
        self.assertTrue(caught.exception.temporary)


# --------------------------------------------------------------------------- #
# Without a worker (the default)
# --------------------------------------------------------------------------- #
@mock.patch("core.applications.products.import_images.download", return_value=png_bytes())
class InlineImportTests(ImportJobBase):
    def test_preview_counts_photos_and_warns_about_bad_links(self, _download):
        body = self.client.post(self.base + "import/", {"file": sheet()}, format="multipart").json()
        self.assertEqual(body["summary"]["images"], 2)
        self.assertEqual(body["columns"]["matched"]["Upload a clear photo of the product"], "image")
        bread = body["rows"][1]
        self.assertEqual(bread["status"], "ready")  # a bad photo link never blocks the product
        self.assertIn("secure web link", bread["warnings"][0])
        self.assertFalse(ProductImport.objects.exists())  # a preview records nothing

    def test_import_then_fetch_photos_in_batches(self, _download):
        response = self._import()
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertFalse(body["background"])
        self.assertEqual(body["images"]["total"], 2)
        self.assertEqual(body["images"]["pending"], 2)

        with override_settings(PRODUCT_IMPORT_IMAGE_BATCH_SIZE=1):
            first = self._process(body["import_id"]).json()
        self.assertEqual(first["processed"], 1)
        self.assertFalse(first["images"]["finished"])
        last = self._process(body["import_id"]).json()
        self.assertTrue(last["images"]["finished"])
        self.assertEqual(last["images"]["done"], 2)

        milk = Product.objects.get(organization=self.org, name="Peak Milk")
        self.assertEqual(ProductImage.objects.filter(product=milk).count(), 2)
        self.assertEqual(ProductImage.objects.filter(product=milk, is_primary=True).count(), 1)
        job = ProductImport.objects.get(pk=body["import_id"])
        self.assertIsNotNone(job.images_finished_at)

    def test_history_and_detail(self, _download):
        import_id = self._import().json()["import_id"]
        listed = self.client.get(self.base + "imports/").json()
        rows = listed["results"] if isinstance(listed, dict) else listed
        self.assertEqual(rows[0]["file_name"], "form.csv")
        self.assertEqual(rows[0]["created_count"], 2)
        self.assertEqual(rows[0]["images"]["total"], 2)
        detail = self.client.get(f"{self.base}imports/{import_id}/").json()
        self.assertEqual(detail["status"], "completed")
        self.assertEqual(detail["report"]["summary"]["created"], 2)

    def test_failed_file_is_kept_in_history(self, _download):
        response = self._import("Name,Price\nSoap,\n")
        self.assertEqual(response.status_code, 400)
        job = ProductImport.objects.get(pk=response.json()["import_id"])
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.error_code, "IMPORT_HAS_ERRORS")


class PhotoFailureTests(ImportJobBase):
    def test_failed_photo_is_listed_and_can_be_retried(self):
        import_id = self._import().json()["import_id"]
        private = ImageFetchError("The photo isn't public. Share it as 'Anyone with the link'.")
        with mock.patch("core.applications.products.import_images.download", side_effect=private):
            body = self._process(import_id).json()
        self.assertEqual(body["images"]["failed"], 2)
        self.assertIn("Anyone with the link", body["images"]["failures"][0]["error"])

        retried = self.client.post(f"{self.base}imports/{import_id}/retry-images/").json()
        self.assertEqual(retried["requeued"], 2)
        with mock.patch("core.applications.products.import_images.download", return_value=png_bytes()):
            self.assertEqual(self._process(import_id).json()["images"]["done"], 2)

    def test_temporary_failure_waits_and_retries(self):
        import_id = self._import().json()["import_id"]
        busy = ImageFetchError("The site is busy.", temporary=True)
        with mock.patch("core.applications.products.import_images.download", side_effect=busy):
            body = self._process(import_id).json()
        self.assertEqual(body["images"]["pending"], 2)  # not failed: waiting to retry
        self.assertGreater(body["retry_in"], 0)
        self.assertTrue(all(i.attempts == 1 for i in ProductImportImage.objects.all()))


class ImportAccessTests(ImportJobBase):
    def test_other_organizations_and_staff_are_refused(self):
        with mock.patch("core.applications.products.import_images.download", return_value=png_bytes()):
            import_id = self._import().json()["import_id"]
        other = OrganizationFactory()
        outsider = UserFactory()
        Membership.objects.create(user=outsider, organization=other,
                                  role=seed_default_roles(other)["owner"], is_active=True)
        self.client.force_authenticate(outsider)
        self.assertIn(self.client.get(f"{self.base}imports/{import_id}/").status_code, (403, 404))
        self.assertIn(self._process(import_id).status_code, (403, 404))

        self.client.force_authenticate(self._member("sales-representative"))
        self.assertEqual(self.client.get(self.base + "imports/").status_code, 403)


# --------------------------------------------------------------------------- #
# With the background worker (BACKGROUND_WORKER_ENABLED=true). Tests run tasks eagerly.
# --------------------------------------------------------------------------- #
@override_settings(BACKGROUND_WORKER_ENABLED=True)
@mock.patch("core.applications.products.import_images.download", return_value=png_bytes())
class BackgroundImportTests(ImportJobBase):
    def test_queued_then_imported_by_the_worker_with_notifications(self, _download):
        with self.captureOnCommitCallbacks(execute=True):
            response = self._import()
        self.assertEqual(response.status_code, 202, response.content)
        job = ProductImport.objects.get(pk=response.json()["import_id"])
        self.assertTrue(job.background)
        self.assertEqual(job.status, "completed")
        self.assertIsNone(job.rows)  # the raw rows are cleared once imported
        self.assertEqual(Product.objects.filter(organization=self.org).count(), 2)
        self.assertEqual(ProductImage.objects.filter(product__organization=self.org).count(), 2)
        titles = set(Notification.objects.filter(recipient=self.owner).values_list("title", flat=True))
        self.assertTrue({"Import finished", "Import photos finished"} <= titles)

        # process-images only reports progress when the worker does the fetching.
        body = self._process(job.pk).json()
        self.assertEqual(body["processed"], 0)
        self.assertTrue(body["images"]["in_background"])

    def test_problems_come_back_at_once_and_nothing_is_queued(self, _download):
        with mock.patch("core.applications.products.tasks.run_product_import.delay") as queued:
            with self.captureOnCommitCallbacks(execute=True):
                response = self._import("Name,Price\nSoap,\n")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "IMPORT_HAS_ERRORS")
        queued.assert_not_called()

    def test_a_redelivered_job_runs_once(self, _download):
        with mock.patch("core.applications.products.tasks.run_product_import.delay"):
            with self.captureOnCommitCallbacks(execute=True):
                job_id = self._import().json()["import_id"]
        run_job(job_id)
        run_job(job_id)  # e.g. the broker delivered it twice
        self.assertEqual(Product.objects.filter(organization=self.org).count(), 2)

    @override_settings(PRODUCT_IMPORT_MAX_ROWS_INLINE=1, PRODUCT_IMPORT_MAX_ROWS_BACKGROUND=10)
    def test_the_worker_takes_bigger_files(self, _download):
        with mock.patch("core.applications.products.tasks.run_product_import.delay"):
            self.assertEqual(self._import().status_code, 202)


class WorkerSettingsTests(TestCase):
    @override_settings(BACKGROUND_WORKER_ENABLED=True, CELERY_TASK_ALWAYS_EAGER=True)
    def test_warns_when_the_worker_is_on_but_tasks_still_run_inline(self):
        self.assertEqual(background_worker_settings()[0].id, "riinox.W001")

    @override_settings(BACKGROUND_WORKER_ENABLED=False, CELERY_TASK_ALWAYS_EAGER=True)
    def test_no_warning_without_a_worker(self):
        self.assertEqual(background_worker_settings(), [])

    def test_queued_rows_keep_only_recognised_columns(self):
        rows = [["Timestamp", "Email Address", "Product name", "Price"], ["1/12", "a@b.ng", "Milk", "2500"]]
        compact = _compact(rows)
        self.assertEqual(compact, [["Product name", "Price"], ["Milk", "2500"]])  # no respondent emails stored
        self.assertEqual(set(match_columns(compact[0])[0].values()), {"name", "price"})


# The shape of a real Google Form export: headings with line breaks, no price column,
# account-prefixed Drive links, "1,136" quantities, a swapped quantity, repeated rows.
FORM_EXPORT = (
    '"Timestamp","Product Name\n","Product Image","Product Code\n","Product categories\n","Product quantity\n"\n'
    '"2026/09/09 4:33:11 PM GMT+1","Sample Lunch Box","https://drive.google.com/u/0/open?usp=forms_web&id=1AbCdEfGhIjKlMnOpQr","91-46","LunchBox","176"\n'
    '"2026/09/09 4:44:58 PM GMT+1","Sample Tote Bag","https://drive.google.com/u/0/open?usp=forms_web&id=1ZyXwVuTsRqPoNmLkJi","72-9/72-10","Bag","1,136"\n'
    '"2026/09/09 4:58:08 PM GMT+1","Sample Ceramic Mug","https://drive.google.com/u/0/open?usp=forms_web&id=1QwErTyUiOpAsDfGhJk","52","Bottle & Mugs","24-11"\n'
    '"2026/09/09 5:04:53 PM GMT+1","Sample Lunch Box","https://drive.google.com/u/0/open?usp=forms_web&id=1LkJhGfDsAqWeRtYuIo","91-34","LunchBox","120"\n'
)


@mock.patch("core.applications.products.import_images.download", return_value=png_bytes())
class GoogleFormExportTests(ImportJobBase):
    def setUp(self):
        super().setUp()
        self.branch = StockLocationFactory(warehouse__organization=self.org).warehouse

    def _send(self, **options):
        data = {"file": sheet(FORM_EXPORT), "location": str(self.branch.pk), **options}
        return self.client.post(self.base + "import/", data, format="multipart")

    def test_form_headings_and_drive_links_are_understood(self, _download):
        body = self._send(default_price="1").json()
        self.assertEqual(
            set(body["columns"]["matched"].values()), {"name", "image", "sku", "category", "quantity"}
        )
        self.assertEqual(body["columns"]["ignored"], ["Timestamp"])
        self.assertEqual(body["summary"]["images"], 3)  # the 3 rows that will import
        self.assertEqual(
            import_images.normalise_link("https://drive.google.com/u/0/open?usp=forms_web&id=1AbCdEfGhIjKlMnOpQr"),
            "https://drive.google.com/uc?export=download&id=1AbCdEfGhIjKlMnOpQr",
        )

    def test_without_a_price_column_a_default_price_is_needed(self, _download):
        body = self._send().json()
        self.assertEqual(body["problems"][0]["code"], "IMPORT_MISSING_COLUMNS")

    def test_default_price_with_skip_invalid_imports_the_good_rows(self, _download):
        response = self._send(default_price="1", dry_run="false", skip_invalid="true")
        self.assertEqual(response.status_code, 201, response.content)
        rows = {r["row"]: r for r in response.json()["rows"]}
        self.assertEqual(rows[2]["status"], "created")
        self.assertIn("default", rows[2]["warnings"][0])  # flagged for a later price fix
        self.assertEqual(rows[3]["status"], "created")  # "1,136" read as 1136
        self.assertIn("whole number", rows[4]["errors"]["quantity"])  # "24-11" left out
        # Same name, different code: a different product. Imported, with its code added to the name.
        self.assertEqual(rows[5]["status"], "created")
        self.assertEqual(rows[5]["name"], "Sample Lunch Box (91-34)")
        self.assertTrue(Product.objects.filter(organization=self.org, name="Sample Lunch Box (91-34)").exists())

        tote = Product.objects.get(organization=self.org, name="Sample Tote Bag")
        self.assertEqual(str(tote.customer_sale_price), "1.00")
        self.assertEqual(tote.category.name, "Bag")
        self.assertEqual(tote.sku, "72-9/72-10")
        from django.db.models import Sum

        from core.applications.inventory.models import Inventory

        self.assertEqual(Inventory.objects.filter(product=tote).aggregate(t=Sum("quantity"))["t"], 1136)


class DuplicateRuleTests(ImportJobBase):
    """With a code, duplicates are found by code; without one, by name."""

    def _preview(self, text):
        return {r["row"]: r for r in self.client.post(
            self.base + "import/", {"file": sheet(text), "default_price": "1"}, format="multipart").json()["rows"]}

    def test_same_code_twice_in_the_file_is_a_duplicate(self):
        rows = self._preview("Name,SKU\nTumbler,19-6\nTumbler big,19-6\n")
        self.assertEqual(rows[2]["status"], "ready")
        self.assertEqual(rows[3]["errors"]["sku"], "Same code as row 2.")

    def test_same_name_different_codes_are_different_products(self):
        rows = self._preview("Name,SKU\nLunch box,91-15\nLunch box,91-34\nLunch box,91-39\n")
        self.assertEqual([r["status"] for r in rows.values()], ["ready"] * 3)
        self.assertEqual(rows[3]["name"], "Lunch box (91-34)")
        self.assertEqual(rows[4]["name"], "Lunch box (91-39)")

    def test_existing_code_is_skipped_but_existing_name_with_a_new_code_is_imported(self):
        Product.objects.create(organization=self.org, name="Lunch box", sku="91-15", customer_sale_price=5)
        rows = self._preview("Name,SKU\nLunch box,91-15\nLunch box,91-34\n")
        self.assertEqual(rows[2]["status"], "skipped")
        self.assertEqual(rows[3]["status"], "ready")
        self.assertEqual(rows[3]["name"], "Lunch box (91-34)")

    def test_without_codes_names_are_still_checked(self):
        rows = self._preview("Name\nGarri\ngarri\n")
        self.assertEqual(rows[3]["errors"]["name"], "Same name as row 2.")


class AnyPhotoFormatTests(TestCase):
    """Phone photos in any format are accepted; formats browsers can't show are converted."""

    def _make(self, fmt, mode="RGB", **save):
        buffer = io.BytesIO()
        Image.new(mode, (16, 12), (10, 120, 200) if mode == "RGB" else (10, 120, 200, 128)).save(
            buffer, format=fmt, **save
        )
        return buffer.getvalue()

    def _opens_as(self, data):
        with Image.open(io.BytesIO(data)) as image:
            return image.format

    def test_web_formats_are_kept_as_they_are(self):
        for fmt, ext in (("JPEG", "jpg"), ("PNG", "png"), ("WEBP", "webp"), ("GIF", "gif")):
            data = self._make(fmt)
            self.assertEqual(import_images.prepare_image(data), (data, ext), fmt)

    def test_phone_camera_mpo_is_stored_as_the_jpeg_it_is(self):
        frames = [Image.new("RGB", (16, 12), "red"), Image.new("RGB", (16, 12), "blue")]
        buffer = io.BytesIO()
        frames[0].save(buffer, format="MPO", save_all=True, append_images=frames[1:])
        data, ext = import_images.prepare_image(buffer.getvalue())
        self.assertEqual(ext, "jpg")
        self.assertIn(self._opens_as(data), ("JPEG", "MPO"))

    def test_iphone_heic_is_converted_to_jpeg(self):
        from pillow_heif import register_heif_opener

        register_heif_opener()
        data, ext = import_images.prepare_image(self._make("HEIF"))
        self.assertEqual(ext, "jpg")
        self.assertEqual(self._opens_as(data), "JPEG")

    def test_other_formats_are_converted(self):
        for fmt in ("BMP", "TIFF"):
            data, ext = import_images.prepare_image(self._make(fmt))
            self.assertEqual((ext, self._opens_as(data)), ("jpg", "JPEG"), fmt)

    def test_transparency_is_kept_as_png(self):
        data, ext = import_images.prepare_image(self._make("TIFF", mode="RGBA"))
        self.assertEqual((ext, self._opens_as(data)), ("png", "PNG"))

    def test_not_a_photo_is_still_refused(self):
        with self.assertRaises(ImageFetchError):
            import_images.prepare_image(b"<html>not a photo</html>")
