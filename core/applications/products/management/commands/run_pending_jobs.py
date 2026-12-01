"""
Finish background work that was queued for a Celery worker, right here.

Use it after switching BACKGROUND_WORKER_ENABLED off (or if the worker was down for a while):
product imports still "queued", and photos still waiting, are processed now instead of waiting
for a worker that no longer exists. Safe to run any time and to run twice: an import already
done is skipped, and photos are claimed one at a time.

    python manage.py run_pending_jobs            # everything waiting
    python manage.py run_pending_jobs --dry-run  # just count
"""

from django.core.management.base import BaseCommand
from django.db.models import Q

from core.applications.products import import_images
from core.applications.products.importer import run_job
from core.applications.products.models import ProductImport
from core.applications.products.models import ProductImportImageStatus
from core.applications.products.models import ProductImportStatus


class Command(BaseCommand):
    help = "Run queued product imports and fetch waiting import photos in this process."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only report what is waiting.")

    def handle(self, *args, **options):
        imports = ProductImport.objects.filter(status=ProductImportStatus.QUEUED, rows__isnull=False)
        photo_jobs = ProductImport.objects.filter(
            Q(images__status=ProductImportImageStatus.PENDING) | Q(images__status=ProductImportImageStatus.PROCESSING)
        ).distinct()
        self.stdout.write(f"Waiting: {imports.count()} imports, photos for {photo_jobs.count()} imports.")
        if options["dry_run"]:
            return

        for job_id in imports.values_list("pk", flat=True):
            run_job(str(job_id))
            self.stdout.write(f"  import {job_id}: done")

        for job in photo_jobs:
            fetched = 0
            while True:
                result = import_images.process_batch(job, size=50, budget_seconds=300)
                fetched += result.processed
                if not result.more_due_now:
                    break
            progress = import_images.progress(job)
            self.stdout.write(
                f"  photos {job.pk}: {fetched} fetched now; {progress['done']} done, {progress['failed']} failed, "
                f"{progress['pending']} waiting to retry"
            )
        self.stdout.write(self.style.SUCCESS("Finished."))
