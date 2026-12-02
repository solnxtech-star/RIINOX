"""Photos left waiting (e.g. a restart cut the worker's run short) are restarted."""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from core.applications.products import import_images
from core.applications.products.models import ProductImportImage
from core.applications.products.tasks import resume_import_images
from core.applications.products.tests.api.test_import_jobs import ImportJobBase


@override_settings(BACKGROUND_WORKER_ENABLED=True)
class ResumeWaitingPhotosTests(ImportJobBase):
    def _import_with_waiting_photos(self):
        # Queue the import's photos but let no worker run them (as if the chain was cut).
        with mock.patch("core.applications.products.tasks.process_import_images.apply_async"), \
                self.captureOnCommitCallbacks(execute=True):
            body = self._import().json()
        return body["import_id"]

    def test_retry_also_restarts_waiting_photos(self):
        import_id = self._import_with_waiting_photos()
        self.assertGreater(ProductImportImage.objects.filter(status="pending").count(), 0)
        with mock.patch("core.applications.products.tasks.process_import_images.apply_async") as queued, \
                self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f"{self.base}imports/{import_id}/retry-images/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["requeued"], 0)  # none failed ...
        queued.assert_called_once()  # ... but the waiting ones were restarted

    def test_safety_net_finds_stalled_imports(self):
        import_id = self._import_with_waiting_photos()
        self.assertEqual(import_images.stalled_jobs(), [])  # fresh: not stalled yet
        ProductImportImage.objects.update(updated_at=timezone.now() - timedelta(minutes=30))
        self.assertEqual(
            [i.replace("-", "") for i in import_images.stalled_jobs()], [import_id.replace("-", "")]
        )
        with mock.patch("core.applications.products.tasks.process_import_images.delay") as queued:
            self.assertEqual(resume_import_images(), 1)
        queued.assert_called_once()
