"""
One-off after deploying stored file sizes: fill `<field>_size` for files uploaded before it
existed, then recount each organization's storage from the stored sizes.

It asks the file storage (Cloudinary) for each old file's size, one file at a time and OUTSIDE
any database transaction, which is exactly what requests no longer do. Safe to re-run: only
rows still missing a size are looked at. A file that no longer exists in storage counts as 0.

    python manage.py backfill_file_sizes            # fill and recount
    python manage.py backfill_file_sizes --dry-run  # just count what's missing
"""

from __future__ import annotations

from collections import defaultdict

from django.apps import apps
from django.core.management.base import BaseCommand
from django.db.models import Sum

from core.applications.subscriptions.services.usage import recount_storage
from core.applications.subscriptions.storage_tracking import size_field

# (model, file field, path from the model to the organization id)
FILES = (
    ("products.ProductImage", "image", "product__organization_id"),
    ("users.Organization", "logo", "pk"),
    ("warehouse.Warehouse", "logo", "organization_id"),
    ("invoice.DocumentTemplate", "file", "organization_id"),
    ("invoice.PurchaseInvoice", "supporting_document", "organization_id"),
    ("purchase.Purchase", "supporting_document", "organization_id"),
    ("payment.PurchasePayment", "supporting_document", "purchase__organization_id"),
)


class Command(BaseCommand):
    help = "Store the size of files uploaded before sizes were recorded, then recount storage."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        unknown_orgs: set[str] = set()
        filled = missing = failed = 0
        for label, field, org_path in FILES:
            model = apps.get_model(label)
            size_attr = size_field(field)
            rows = model.objects.filter(**{f"{size_attr}__isnull": True}).exclude(**{field: ""}).exclude(
                **{f"{field}__isnull": True}
            )
            if options["dry_run"]:
                self.stdout.write(f"{label}.{field}: {rows.count()} without a size")
                continue
            for row_id, name, org_id in rows.values_list("pk", field, org_path).iterator(chunk_size=200):
                storage = model._meta.get_field(field).storage
                try:
                    size = int(storage.size(name)) if storage.exists(name) else 0
                    missing += 0 if size else 1
                except Exception as exc:  # noqa: BLE001 - storage hiccup: leave it for the next run
                    failed += 1
                    if org_id:
                        unknown_orgs.add(str(org_id))
                    self.stderr.write(f"{label} {row_id}: {exc.__class__.__name__}: {exc}")
                    continue
                model.objects.filter(pk=row_id).update(**{size_attr: size})
                filled += 1
        if options["dry_run"]:
            return

        # Recount each organization's storage from the stored sizes (skipping any with a size
        # still unknown, so a storage hiccup never lowers someone's count by mistake).
        totals: dict[str, int] = defaultdict(int)
        for label, field, org_path in FILES:
            model = apps.get_model(label)
            for org_id, total in (
                model.objects.exclude(**{f"{org_path}__isnull": True})
                .values_list(org_path)
                .annotate(total=Sum(size_field(field)))
                .order_by()
            ):
                totals[str(org_id)] += int(total or 0)
        recounted = 0
        for org_id, total in totals.items():
            if org_id in unknown_orgs:
                continue
            recount_storage(org_id, total)
            recounted += 1
        self.stdout.write(self.style.SUCCESS(
            f"Sizes stored: {filled} ({missing} files no longer exist, counted as 0); failed: {failed}. "
            f"Storage recounted for {recounted} organizations."
        ))
