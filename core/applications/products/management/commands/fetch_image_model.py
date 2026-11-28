from django.core.management.base import BaseCommand

from core.applications.products.image_search import ensure_model


class Command(BaseCommand):
    help = "Download and checksum-verify the search-by-photo model (run at deploy so the first search isn't slow)."

    def handle(self, *args, **options):
        path = ensure_model()
        self.stdout.write(self.style.SUCCESS(f"Image model ready: {path}"))
