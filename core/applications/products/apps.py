from django.apps import AppConfig


class ProductsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'core.applications.products'

    def ready(self):
        from core.applications.products import checks  # noqa: F401  (registers startup checks)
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
            from core.helper.background import run_in_background

            # Worker: queued with retries. No worker: indexed once after commit; a failure is
            # logged and picked up later by `manage.py build_image_index` or the hourly job.
            run_in_background(index_product_image, str(instance.pk))

        post_save.connect(index_new_photo, sender=ProductImage, weak=False, dispatch_uid="products:index_new_photo")
