from django.core.management.base import BaseCommand

from core.applications.products.image_search import images_needing_index
from core.applications.products.image_search import index_image


class Command(BaseCommand):
    help = (
        "Make search-by-photo vectors for product photos that lack one. --rebuild redoes every photo "
        "(after switching to a new model). --queue sends the work to Celery instead of doing it here."
    )

    def add_arguments(self, parser):
        parser.add_argument("--organization", help="Only this organization's photos (id).")
        parser.add_argument("--rebuild", action="store_true")
        parser.add_argument("--queue", action="store_true")

    def handle(self, *args, **options):
        ids = list(images_needing_index(organization_id=options.get("organization"), rebuild=options["rebuild"]))
        if options["queue"]:
            from core.applications.products.tasks import index_product_image

            for image_id in ids:
                index_product_image.delay(str(image_id))
            self.stdout.write(self.style.SUCCESS(f"Queued {len(ids)} photos."))
            return
        done = failed = 0
        for image_id in ids:
            try:
                done += int(index_image(image_id))
            except Exception as exc:  # keep going; report at the end
                failed += 1
                self.stderr.write(f"{image_id}: {exc.__class__.__name__}: {exc}")
        self.stdout.write(self.style.SUCCESS(f"Indexed {done} photos, {failed} failed."))
