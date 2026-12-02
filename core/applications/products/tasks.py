"""Products background jobs: search-by-photo indexing (products.image_search)."""

from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger(__name__)

BATCH = 200


@shared_task(
    name="products.index_product_image",
    autoretry_for=(Exception,),
    retry_backoff=30,
    retry_backoff_max=600,
    max_retries=5,
    acks_late=True,
)
def index_product_image(image_id: str) -> bool:
    """Make the search vector of one uploaded photo. Retried with backoff (storage or model hiccups)."""
    from core.applications.products.image_search import index_image

    return index_image(image_id)


@shared_task(name="products.index_missing_images")
def index_missing_images(limit: int = BATCH) -> int:
    """
    Safety net, run every hour: index photos that have no vector for the current model
    (an upload whose job failed for good, or photos from before the feature).
    """
    from core.applications.products.image_search import images_needing_index

    ids = list(images_needing_index()[:limit])
    for image_id in ids:
        index_product_image.delay(str(image_id))
    if ids:
        logger.info("image_search.backfill queued=%s", len(ids))
    return len(ids)


# --------------------------------------------------------------------------- #
# Product import (only queued when settings.BACKGROUND_WORKER_ENABLED is true)
# --------------------------------------------------------------------------- #
@shared_task(
    name="products.run_product_import",
    acks_late=True,  # a worker killed mid-import gets the job redelivered (re-running is safe)
    soft_time_limit=15 * 60,
    time_limit=16 * 60,
)
def run_product_import(job_id: str) -> None:
    """Import a queued file. The job records the outcome; the person who started it is notified."""
    from core.applications.products.importer import run_job

    run_job(job_id)


@shared_task(name="products.process_import_images", acks_late=True, soft_time_limit=4 * 60, time_limit=5 * 60)
def process_import_images(job_id: str) -> int:
    """
    Fetch the next batch of an import's photos, then queue itself again until none are left.
    Short batches keep the queue fair: one shop's 5,000 photos don't hold up another's 20.
    """
    from django.conf import settings

    from core.applications.products import import_images
    from core.applications.products.models import ProductImport

    job = ProductImport.objects.filter(pk=job_id).first()
    if job is None:
        return 0
    result = import_images.process_batch(
        job, size=max(settings.PRODUCT_IMPORT_IMAGE_BATCH_SIZE, 25), budget_seconds=3 * 60
    )
    if result.more_due_now:
        process_import_images.delay(job_id)
    elif result.retry_in is not None:
        process_import_images.apply_async((job_id,), countdown=result.retry_in)
    return result.processed



@shared_task(name="products.resume_import_images")
def resume_import_images() -> int:
    """
    Every 10 minutes (beat): restart the photo fetching of imports that stopped making progress
    (a deploy or restart killed the worker mid-chain). Each photo is claimed by one run only, so
    restarting a run that is in fact still alive does no harm.
    """
    from core.applications.products import import_images

    job_ids = import_images.stalled_jobs()
    for job_id in job_ids:
        process_import_images.delay(job_id)
    if job_ids:
        logger.info("product_import.photos_resumed jobs=%s", len(job_ids))
    return len(job_ids)
