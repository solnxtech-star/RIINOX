from django.apps import AppConfig


class ProductsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'core.applications.products'

    def ready(self):
        from django.db import transaction
        from django.db.models.signals import post_save

        from core.applications.products.models import ProductImage

        def index_new_photo(sender, instance, created, raw=False, **kwargs):
            """A new or replaced product photo gets its search vector in the background, after commit."""
            if raw or not instance.image:
                return
            from django.conf import settings

            if not getattr(settings, "IMAGE_SEARCH_AUTO_INDEX", True):
                return
            from core.applications.products.tasks import index_product_image

            image_id = str(instance.pk)
            transaction.on_commit(lambda: _queue(index_product_image, image_id))

        post_save.connect(index_new_photo, sender=ProductImage, weak=False, dispatch_uid="products:index_new_photo")


def _queue(task, image_id: str) -> None:
    import logging

    from django.conf import settings

    logger = logging.getLogger(__name__)
    if getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
        # No worker: index right here, once. Celery's eager retries would repeat a failure
        # several times inside the upload request; instead a failure is logged and the photo is
        # picked up later by `manage.py build_image_index` (or the hourly job, once beat runs).
        from core.applications.products.image_search import index_image

        try:
            index_image(image_id)
        except Exception:
            logger.exception("image_search.index_failed image=%s", image_id)
        return
    try:
        task.delay(image_id)
    except Exception:  # a broker outage must not break the upload; the hourly job catches up
        logger.exception("image_search.queue_failed image=%s", image_id)
