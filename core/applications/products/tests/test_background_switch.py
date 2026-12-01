"""BACKGROUND_WORKER_ENABLED: one switch for all background work (core/helper/background.py)."""

from __future__ import annotations

import io
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.test import override_settings

from core.applications.products.checks import background_worker_settings
from core.applications.products.models import Product
from core.applications.products.models import ProductImport
from core.applications.products.tests.api.test_import_jobs import ImportJobBase
from core.applications.products.tests.api.test_import_jobs import png_bytes
from core.helper.background import run_in_background


class _Task:
    """Stands in for a Celery task."""

    name = "tests.fake"

    def __init__(self, error=None):
        self.ran_inline = []
        self.queued = []
        self.error = error

    def run(self, *args, **kwargs):
        if self.error:
            raise self.error
        self.ran_inline.append(args)

    def apply_async(self, args=(), kwargs=None, countdown=None):
        if self.error:
            raise self.error
        self.queued.append((args, countdown))


class RunInBackgroundTests(TestCase):
    @override_settings(BACKGROUND_WORKER_ENABLED=False)
    def test_without_a_worker_it_runs_inline_after_commit(self):
        task = _Task()
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            run_in_background(task, "a")
        self.assertEqual(task.ran_inline, [])  # nothing before the commit
        for callback in callbacks:
            callback()
        self.assertEqual(task.ran_inline, [("a",)])

    @override_settings(BACKGROUND_WORKER_ENABLED=False)
    def test_an_inline_failure_never_breaks_the_caller(self):
        with self.assertLogs("core.helper.background", "ERROR"), self.captureOnCommitCallbacks(execute=True):
            run_in_background(_Task(error=OSError("storage down")), "a")

    @override_settings(BACKGROUND_WORKER_ENABLED=True)
    def test_with_a_worker_it_is_queued(self):
        task = _Task()
        with self.captureOnCommitCallbacks(execute=True):
            run_in_background(task, "a", countdown=30)
        self.assertEqual(task.queued, [(("a",), 30)])
        self.assertEqual(task.ran_inline, [])

    @override_settings(BACKGROUND_WORKER_ENABLED=True)
    def test_a_broker_outage_never_breaks_the_caller(self):
        with self.assertLogs("core.helper.background", "ERROR"), self.captureOnCommitCallbacks(execute=True):
            run_in_background(_Task(error=ConnectionError("redis down")), "a")


class StartupCheckTests(TestCase):
    @override_settings(BACKGROUND_WORKER_ENABLED=True, CELERY_TASK_ALWAYS_EAGER=False,
                       NOTIFICATION_EMAIL_MODE="celery", CELERY_BROKER_URL="redis://x")
    def test_a_consistent_switch_is_quiet(self):
        self.assertEqual(background_worker_settings(), [])

    @override_settings(BACKGROUND_WORKER_ENABLED=False, CELERY_TASK_ALWAYS_EAGER=True, NOTIFICATION_EMAIL_MODE="thread")
    def test_no_worker_is_quiet(self):
        self.assertEqual(background_worker_settings(), [])

    @override_settings(BACKGROUND_WORKER_ENABLED=True, CELERY_TASK_ALWAYS_EAGER=True,
                       NOTIFICATION_EMAIL_MODE="thread", CELERY_BROKER_URL="")
    def test_half_done_switch_is_flagged(self):
        ids = {w.id for w in background_worker_settings()}
        self.assertEqual(ids, {"riinox.W001", "riinox.W002", "riinox.W004"})

    @override_settings(BACKGROUND_WORKER_ENABLED=False, NOTIFICATION_EMAIL_MODE="celery")
    def test_celery_emails_without_a_worker_are_flagged(self):
        self.assertEqual([w.id for w in background_worker_settings()], ["riinox.W003"])


@mock.patch("core.applications.products.import_images.download", return_value=png_bytes())
class SwitchingTheWorkerOffTests(ImportJobBase):
    def _queue_with_worker(self):
        """An import accepted while the worker was on, but never run (the worker was then removed)."""
        with override_settings(BACKGROUND_WORKER_ENABLED=True), \
                mock.patch("core.applications.products.tasks.run_product_import.apply_async"), \
                self.captureOnCommitCallbacks(execute=True):
            response = self._import()
        self.assertEqual(response.status_code, 202)
        return response.json()["import_id"]

    def test_run_pending_jobs_finishes_queued_imports_and_photos(self, _download):
        import_id = self._queue_with_worker()
        self.assertEqual(ProductImport.objects.get(pk=import_id).status, "queued")

        out = io.StringIO()
        call_command("run_pending_jobs", stdout=out)
        job = ProductImport.objects.get(pk=import_id)
        self.assertEqual(job.status, "completed")
        self.assertEqual(Product.objects.filter(organization=self.org).count(), 2)
        self.assertEqual(self.client.get(f"{self.base}imports/{import_id}/").json()["images"]["done"], 2)
        call_command("run_pending_jobs", stdout=io.StringIO())  # running it again is harmless
        self.assertEqual(Product.objects.filter(organization=self.org).count(), 2)

    def test_photos_queued_for_a_worker_are_fetched_by_the_page_once_it_is_off(self, _download):
        with override_settings(BACKGROUND_WORKER_ENABLED=True), \
                mock.patch("core.applications.products.tasks.process_import_images.apply_async"), \
                self.captureOnCommitCallbacks(execute=True):
            import_id = self._import().json()["import_id"]
        # The worker never fetched them; with the switch off the page's calls do.
        body = self._process(import_id).json()
        self.assertFalse(body["images"]["in_background"])
        self.assertEqual(body["images"]["done"], 2)
