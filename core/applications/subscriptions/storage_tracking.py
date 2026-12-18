"""
Count uploaded files against the plan's storage limit (Plan.storage_limit_mb).

Model signals cover every way a file is saved (services, serializers, admin), so no
upload path can forget the check:

* before a row is saved with a NEW file, its size is read from the upload itself (in memory,
  no network) and stored on the row (`<field>_size`), and the plan's room is checked
  (PLAN_LIMIT_REACHED stops the save before anything is uploaded);
* the bytes are added to the counter only AFTER the transaction commits, so the counter row is
  never locked while the file travels to the storage provider, and a failed or rolled-back
  upload is never counted;
* a replaced or deleted file's size is released after commit, using the size stored on the row:
  the storage provider is never asked (that used to be an HTTP call with no timeout inside the
  database transaction).

Rows from before sizes were stored have `<field>_size` = NULL: run
`manage.py backfill_file_sizes` once (outside any request) to fill them and recount.

Only files people upload count. Files the system generates itself (report exports,
receipt PDFs) are not the customer's doing and don't use their storage.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from django.apps import apps
from django.db.models.signals import post_delete
from django.db.models.signals import post_save
from django.db.models.signals import pre_save

from core.applications.subscriptions.services.usage import add_storage_after_commit
from core.applications.subscriptions.services.usage import check_storage_room
from core.applications.subscriptions.services.usage import release_storage_after_commit

logger = logging.getLogger("billing")

# (app_label.Model, file field, organization id of a row). None = shared/system file: not counted.
TRACKED_FILES: tuple[tuple[str, str, Callable[[Any], Any]], ...] = (
    ("products.ProductImage", "image", lambda row: row.product.organization_id),
    ("users.Organization", "logo", lambda row: row.pk),
    ("warehouse.Warehouse", "logo", lambda row: row.organization_id),
    ("invoice.DocumentTemplate", "file", lambda row: row.organization_id),
    ("invoice.PurchaseInvoice", "supporting_document", lambda row: row.organization_id),
    ("purchase.Purchase", "supporting_document", lambda row: row.organization_id),
    ("payment.PurchasePayment", "supporting_document", lambda row: row.purchase.organization_id),
)

_REPLACED_ATTR = "_storage_replaced_bytes"


def size_field(field_name: str) -> str:
    """The column holding a file field's size in bytes."""
    return f"{field_name}_size"


def _upload_size(field_file: Any) -> int:
    """Size of a NEW upload, from the uploaded content itself (no storage call)."""
    try:
        return int(field_file.size or 0)
    except Exception:  # a broken upload: let the save fail on its own terms, count nothing
        logger.warning("storage_tracking.size_unknown", extra={"name": getattr(field_file, "name", "")})
        return 0


def _is_new_upload(field_file: Any) -> bool:
    return bool(field_file) and not getattr(field_file, "_committed", True)


def _make_receivers(model: Any, field_name: str, organization_of: Callable[[Any], Any]) -> None:
    size_attr = size_field(field_name)

    def before_save(sender, instance, raw=False, **kwargs):
        if raw:  # loading fixtures
            return
        new_file = getattr(instance, field_name)
        if not _is_new_upload(new_file):
            if not new_file and getattr(instance, size_attr, None):
                setattr(instance, size_attr, None)  # file cleared
            return
        size = _upload_size(new_file)
        setattr(instance, size_attr, size)
        if sender is Organization and instance._state.adding:
            # A logo sent while the organization is being created: it has no
            # subscription yet to count against (later logo changes are counted).
            return
        organization_id = organization_of(instance)
        if organization_id is None:
            return
        check_storage_room(organization_id, size)
        if instance.pk and not instance._state.adding:
            previous = sender.objects.filter(pk=instance.pk).values_list(size_attr, flat=True).first()
            setattr(instance, _REPLACED_ATTR, previous or 0)
        setattr(instance, "_storage_added_bytes", size)

    def after_save(sender, instance, raw=False, update_fields=None, **kwargs):
        if update_fields is not None and field_name in update_fields and size_attr not in update_fields:
            # save(update_fields=[...]) without the size column: store it directly.
            sender.objects.filter(pk=instance.pk).update(**{size_attr: getattr(instance, size_attr)})
        added = getattr(instance, "_storage_added_bytes", 0)
        replaced = getattr(instance, _REPLACED_ATTR, 0)
        if not (added or replaced):
            return
        organization_id = organization_of(instance)
        if added:
            add_storage_after_commit(organization_id, added)
            setattr(instance, "_storage_added_bytes", 0)
        if replaced:
            release_storage_after_commit(organization_id, replaced)
            setattr(instance, _REPLACED_ATTR, 0)

    def after_delete(sender, instance, **kwargs):
        try:
            organization_id = organization_of(instance)
        except Exception:  # parent already gone in a cascade: its counter goes with it
            return
        if organization_id is not None:
            release_storage_after_commit(organization_id, getattr(instance, size_attr, None) or 0)

    uid = f"storage:{model._meta.label_lower}:{field_name}"
    pre_save.connect(before_save, sender=model, weak=False, dispatch_uid=f"{uid}:pre")
    post_save.connect(after_save, sender=model, weak=False, dispatch_uid=f"{uid}:post")
    post_delete.connect(after_delete, sender=model, weak=False, dispatch_uid=f"{uid}:delete")


Organization: Any = None


def connect() -> None:
    """Called from SubscriptionsConfig.ready()."""
    global Organization  # noqa: PLW0603 - resolved once the app registry is ready
    Organization = apps.get_model("users.Organization")
    for label, field_name, organization_of in TRACKED_FILES:
        _make_receivers(apps.get_model(label), field_name, organization_of)
