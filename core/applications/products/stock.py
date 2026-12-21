"""
Stock by branch, variant, batch and storage area, for one product.

- Opening stock rows at product creation: each row is a branch + quantity, with an optional
  variant (by its SKU), batch (by its number, created if new, with an expiry date) and
  storage area. Every row goes through `create_opening_stock` (ledger entry, stock, audit).
- The stock view: what is held, row by row, in the caller's locations.
- Storage areas: one per stock row (a product/variant/batch at a branch lives in one bin).
  `place_stock` moves a row to another bin of the same branch, or takes it out of one.
  Quantities never change here.
- Batch corrections: a mistyped batch number or expiry date. Audited with old and new values.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from django.db import transaction
from rest_framework.exceptions import ValidationError

from core.applications.inventory.models import Inventory
from core.applications.inventory.services import StockTarget, create_opening_stock
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.audit.services import record as audit_record
from core.applications.products.models import Product, ProductBatch, ProductVariant
from core.helper.custom_exceptions import BusinessRuleError

MAX_OPENING_ROWS = 200


# --------------------------------------------------------------------------- #
# Opening stock rows
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class OpeningRow:
    warehouse: Any
    quantity: int
    variant_sku: str = ""
    batch_number: str = ""
    expiry_date: date | None = None
    location: Any = None


def check_opening_rows(
    rows: list[OpeningRow],
    *,
    track_inventory: bool,
    track_batches: bool,
    variant_skus: set[str] | None,
) -> int:
    """
    Rules that don't need the saved product. Returns the total quantity.
    `variant_skus`: the SKUs of the variants sent in the same request (None = no variants).
    """
    if not rows:
        return 0
    if len(rows) > MAX_OPENING_ROWS:
        raise ValidationError({"opening_stock_rows": f"At most {MAX_OPENING_ROWS} rows."})
    if not track_inventory:
        raise ValidationError({"opening_stock_rows": "This product doesn't track stock, so it has no opening stock."})

    seen: set[tuple] = set()
    for index, row in enumerate(rows):
        where = f"opening_stock_rows[{index}]"
        if row.quantity <= 0:
            raise ValidationError({where: "Quantity must be at least 1."})
        if variant_skus:
            if not row.variant_sku:
                raise ValidationError({where: "This product has variants: say which one (variant_sku)."})
            if row.variant_sku not in variant_skus:
                raise ValidationError({where: f"No variant with SKU '{row.variant_sku}' in this product."})
        elif row.variant_sku:
            raise ValidationError({where: "This product has no variants; leave variant_sku out."})
        if track_batches and not row.batch_number:
            raise ValidationError({where: "This product tracks batches: give a batch_number."})
        if row.expiry_date and not row.batch_number:
            raise ValidationError({where: "An expiry date belongs to a batch: give a batch_number too."})
        if row.location is not None and row.location.warehouse_id != row.warehouse.pk:
            raise ValidationError({where: "That storage area is in a different branch."})
        if row.location is not None and not row.location.is_active:
            raise ValidationError({where: "That storage area is inactive."})
        key = (row.warehouse.pk, row.variant_sku, row.batch_number)
        if key in seen:
            raise ValidationError({where: "Same branch, variant and batch as an earlier row: combine them."})
        seen.add(key)
    return sum(row.quantity for row in rows)


def apply_opening_rows(product: Product, rows: list[OpeningRow], *, user: Any) -> None:
    """Record each row's opening stock. Call inside create_product's transaction, after variants and batches."""
    for index, row in enumerate(rows):
        variant = None
        if row.variant_sku:
            variant = ProductVariant.objects.filter(product=product, sku=row.variant_sku).first()
        batch = None
        if row.batch_number:
            batch, created = ProductBatch.objects.get_or_create(
                product=product, batch_number=row.batch_number, defaults={"expiry_date": row.expiry_date},
            )
            if not created and row.expiry_date and batch.expiry_date != row.expiry_date:
                if batch.expiry_date is not None:
                    raise ValidationError({f"opening_stock_rows[{index}]": (
                        f"Batch {row.batch_number} already has expiry {batch.expiry_date:%d %b %Y}.")})
                batch.expiry_date = row.expiry_date
                batch.save(update_fields=["expiry_date", "updated_at"])
        create_opening_stock(
            StockTarget(product=product, variant=variant, batch=batch),
            warehouse=row.warehouse, quantity=row.quantity, user=user,
        )
        if row.location is not None:
            Inventory.objects.filter(
                product=product, variant=variant, batch=batch, warehouse=row.warehouse,
            ).update(location=row.location)


# --------------------------------------------------------------------------- #
# The stock view
# --------------------------------------------------------------------------- #
def stock_rows(product: Product, *, scope: Any = None, warehouse_id: Any = None, include_empty: bool = False):
    queryset = (
        Inventory.objects.filter(product=product)
        .select_related("warehouse", "variant", "batch", "location")
        .order_by("warehouse__name", "variant__name", "batch__expiry_date", "batch__batch_number")
    )
    if scope is not None:
        queryset = scope.apply(queryset, "warehouse")
    if warehouse_id:
        queryset = queryset.filter(warehouse_id=warehouse_id)
    if not include_empty:
        queryset = queryset.exclude(quantity=0)
    return queryset


# --------------------------------------------------------------------------- #
# Storage areas
# --------------------------------------------------------------------------- #
@transaction.atomic
def place_stock(
    product: Product, inventory_id: Any, *, location: Any, actor: Any, scope: Any = None, audit_context: Any = None,
) -> Inventory:
    """Put one stock row in a storage area of its branch (or none, with location=None)."""
    rows = Inventory.objects.select_for_update().filter(product=product)
    if scope is not None:
        rows = scope.apply(rows, "warehouse")
    row = rows.filter(pk=inventory_id).first()
    if row is None:
        raise BusinessRuleError("STOCK_ROW_NOT_FOUND", "Stock row not found for this product.",
                                status_code=404, extra={"inventory_id": str(inventory_id)})
    if location is not None:
        if location.warehouse_id != row.warehouse_id:
            raise ValidationError({"location_id": "That storage area is in a different branch."})
        if not location.is_active:
            raise ValidationError({"location_id": "That storage area is inactive."})
    if row.location_id == getattr(location, "pk", None):
        return row
    before = {"location_id": str(row.location_id) if row.location_id else None,
              "location_name": row.location.name if row.location_id else None}
    row.location = location
    row.save(update_fields=["location", "updated_at"])
    audit_record(
        action=AuditAction.INVENTORY_STOCK_PLACED, organization=product.organization, actor=actor, resource=product,
        previous_values=before,
        new_values={"location_id": str(location.pk) if location else None,
                    "location_name": location.name if location else None},
        metadata={"inventory_id": str(row.pk), "warehouse_id": str(row.warehouse_id),
                  "batch_id": str(row.batch_id) if row.batch_id else None, "quantity": row.quantity},
        context=audit_context,
    )
    return row


# --------------------------------------------------------------------------- #
# Batch corrections
# --------------------------------------------------------------------------- #
CORRECTABLE_BATCH_FIELDS = ("batch_number", "expiry_date")


@transaction.atomic
def correct_batch(
    product: Product, batch_id: Any, *, changes: dict[str, Any], actor: Any, audit_context: Any = None,
) -> ProductBatch:
    """Fix a batch's number or expiry date. Quantities change only through stock adjustments."""
    batch = ProductBatch.objects.select_for_update().filter(product=product, pk=batch_id).first()
    if batch is None:
        raise BusinessRuleError("BATCH_NOT_FOUND", "Batch not found for this product.",
                                status_code=404, extra={"batch_id": str(batch_id)})
    changes = {key: value for key, value in changes.items() if key in CORRECTABLE_BATCH_FIELDS}
    if "batch_number" in changes:
        number = (changes["batch_number"] or "").strip()
        if not number:
            raise ValidationError({"batch_number": "A batch number can't be blank."})
        if ProductBatch.objects.filter(product=product, batch_number=number).exclude(pk=batch.pk).exists():
            raise ValidationError({"batch_number": f"This product already has a batch {number}."})
        changes["batch_number"] = number

    changed = {key: value for key, value in changes.items() if getattr(batch, key) != value}
    if not changed:
        return batch
    before = {key: _plain(getattr(batch, key)) for key in changed}
    for key, value in changed.items():
        setattr(batch, key, value)
    batch.save(update_fields=[*changed, "updated_at"])
    audit_record(
        action=AuditAction.PRODUCT_BATCH_CORRECTED, organization=product.organization, actor=actor, resource=product,
        previous_values=before, new_values={key: _plain(value) for key, value in changed.items()},
        metadata={"batch_id": str(batch.pk), "batch_number": batch.batch_number}, context=audit_context,
    )
    return batch


def _plain(value: Any) -> Any:
    return value.isoformat() if isinstance(value, date) else value
