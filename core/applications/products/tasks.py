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
