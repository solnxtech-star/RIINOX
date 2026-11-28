"""
Count uploaded files against the plan's storage limit (Plan.storage_limit_mb).

Model signals cover every way a file is saved (services, serializers, admin), so no
upload path can forget the check:

* before a row is saved with a NEW file, its size is reserved with
  `consume_storage`. Over the limit, that raises PLAN_LIMIT_REACHED and the row is
  not saved. The counter lives in the same database transaction, so a save that
  fails later gives the space back automatically;
* a replaced file's size is released after the new one is saved;
* a deleted row's file size is released.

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

from core.applications.subscriptions.services.usage import consume_storage
from core.applications.subscriptions.services.usage import release_storage

logger = logging.getLogger("billing")

# (app_label.Model, file field, organization id of a row). None = shared/system file: not counted.
TRACKED_FILES: tuple[tuple[str, str, Callable[[Any], Any]], ...] = (
    ("products.ProductImage", "image", lambda row: row.product.organization_id),
    ("users.Organization", "logo", lambda row: row.pk),
    ("invoice.DocumentTemplate", "file", lambda row: row.organization_id),
    ("invoice.PurchaseInvoice", "supporting_document", lambda row: row.organization_id),
    ("purchase.Purchase", "supporting_document", lambda row: row.organization_id),
    ("payment.PurchasePayment", "supporting_document", lambda row: row.purchase.organization_id),
)

_REPLACED_ATTR = "_storage_replaced_bytes"


def _file_size(field_file: Any) -> int:
    """Size of a stored file in bytes; 0 if there is none or the storage can't tell."""
    if not field_file:
        return 0
    try:
        return int(field_file.size or 0)
    except Exception:  # missing file, storage outage: never block a delete on accounting
        logger.warning("storage_tracking.size_unknown", extra={"name": getattr(field_file, "name", "")})
        return 0


def _is_new_upload(field_file: Any) -> bool:
    return bool(field_file) and not getattr(field_file, "_committed", True)


def _make_receivers(model: Any, field_name: str, organization_of: Callable[[Any], Any]) -> None:
    def before_save(sender, instance, raw=False, **kwargs):
        if raw:  # loading fixtures
            return
        new_file = getattr(instance, field_name)
        if not _is_new_upload(new_file):
            return
        if sender is Organization and instance._state.adding:
            # A logo sent while the organization is being created: it has no
            # subscription yet to count against (later logo changes are counted).
            return
        organization_id = organization_of(instance)
        if organization_id is None:
            return
        consume_storage(organization_id, _file_size(new_file))
        if instance.pk and not instance._state.adding:
            previous = sender.objects.filter(pk=instance.pk).only(field_name).first()
            if previous is not None:
                setattr(instance, _REPLACED_ATTR, _file_size(getattr(previous, field_name)))

    def after_save(sender, instance, raw=False, **kwargs):
        replaced = getattr(instance, _REPLACED_ATTR, 0)
        if replaced:
            release_storage(organization_of(instance), replaced)
            setattr(instance, _REPLACED_ATTR, 0)

    def after_delete(sender, instance, **kwargs):
        try:
            organization_id = organization_of(instance)
        except Exception:  # parent already gone in a cascade: its counter goes with it
            return
        if organization_id is not None:
            release_storage(organization_id, _file_size(getattr(instance, field_name)))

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
