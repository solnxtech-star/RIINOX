from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING
from typing import Any

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from core.applications.inventory.services import StockTarget
from core.applications.inventory.services import create_opening_stock
from core.applications.business.services import get_settings as get_business_settings
from core.applications.products.stock import apply_opening_rows, check_opening_rows
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.audit.services import record as audit_record
from core.applications.products.models import NO_STOCK_CODE_TYPES
from core.applications.products.attributes import apply_options
from core.applications.products.bulk_discounts import validate_rules as validate_bulk_rules
from core.applications.products.units import validate_conversions
from core.applications.products.models import Brand
from core.applications.products.models import Category
from core.applications.products.models import Product
from core.applications.products.models import ProductBatch
from core.applications.products.models import ProductBulkDiscount
from core.applications.products.models import ProductImage
from core.applications.products.models import ProductUnitConversion
from core.applications.products.models import ProductVariant
from core.applications.subscriptions.services.entitlements import (
    ensure_subscription_active,
)
from core.applications.subscriptions.services.usage import consume_usage
from core.applications.subscriptions.services.usage import release_usage
from core.applications.users.services import has_org_permission
from core.helper.enums import PermissionCode
from core.helper.enums import ProductStatusChoices
from core.helper.enums import ProductTypeChoices
from core.helper.enums import UsageMetric

if TYPE_CHECKING:
    from core.applications.users.models import Organization
    from core.applications.users.models import User
    from core.applications.warehouse.models import Warehouse

__all__ = [
    "ProductRelationsInput",
    "add_product_image",
    "archive_product",
    "delete_product_image",
    "generate_sku",
    "update_product_image",
    "create_brand",
    "create_category",
    "create_product",
    "delete_product",
    "get_unit_multiplier",
    "resolve_or_create_product_batch",
    "restore_product",
    "update_product",
]


@dataclass(frozen=True, slots=True)
class ProductRelationsInput:
    """Parameter object carrying nested product relations and opening stock details."""

    quantity_in_stock: int = 0
    warehouse: Warehouse | None = None
    batches: list[dict[str, Any]] | None = None
    bulk_discounts: list[dict[str, Any]] | None = None
    unit_conversions: list[dict[str, Any]] | None = None
    variants: list[dict[str, Any]] | None = None
    # Opening stock per branch / variant / batch / storage area (products.stock.OpeningRow).
    # Instead of quantity_in_stock + warehouse, not with them.
    opening_rows: list[Any] | None = None


def _validate_relation_cost_permissions(
    user: User,
    organization: Organization,
    relations: ProductRelationsInput,
) -> None:
    if relations.batches and any(
        b.get("cost_price") is not None for b in relations.batches
    ):
        if not has_org_permission(
            user, organization, PermissionCode.EDIT_PRODUCT_COSTS
        ):
            raise PermissionDenied(
                "You do not have permission to set or edit batch costs."
            )

    if relations.variants and any(
        v.get("purchase_cost") is not None for v in relations.variants
    ):
        if not has_org_permission(
            user, organization, PermissionCode.EDIT_PRODUCT_COSTS
        ):
            raise PermissionDenied(
                "You do not have permission to set or edit variant purchase costs."
            )


def _validate_product_permissions(
    *,
    user: User,
    organization: Organization,
    relations: ProductRelationsInput,
    product_fields: dict[str, Any],
    existing_product: Product | None = None,
) -> None:
    if existing_product is None:
        if not has_org_permission(user, organization, PermissionCode.CREATE_PRODUCT):
            raise PermissionDenied(
                "You do not have permission to create products in this organization."
            )
        if any(product_fields.get(f) for f in ("purchase_cost", "vendor_sale_cost")):
            if not has_org_permission(
                user, organization, PermissionCode.EDIT_PRODUCT_COSTS
            ):
                raise PermissionDenied(
                    "You do not have permission to set product costs."
                )
    else:
        if not has_org_permission(user, organization, PermissionCode.EDIT_PRODUCT):
            raise PermissionDenied(
                "You do not have permission to edit products in this organization."
            )
        cost_fields = ("purchase_cost", "vendor_sale_cost")
        if any(
            product_fields.get(f) is not None
            and product_fields.get(f) != getattr(existing_product, f)
            for f in cost_fields
        ):
            if not has_org_permission(
                user, organization, PermissionCode.EDIT_PRODUCT_COSTS
            ):
                raise PermissionDenied(
                    "You do not have permission to edit product costs."
                )
        if (
            "customer_sale_price" in product_fields
            and product_fields["customer_sale_price"]
            != existing_product.customer_sale_price
        ):
            if not has_org_permission(
                user, organization, PermissionCode.EDIT_SELLING_PRICE
            ):
                raise PermissionDenied(
                    "You do not have permission to edit selling prices in this organization."
                )

    _validate_relation_cost_permissions(user, organization, relations)


def _validate_product_tenant_references(
    organization: Organization,
    product_fields: dict[str, Any],
) -> None:
    category = product_fields.get("category")
    if category and getattr(category, "organization_id", None) != organization.id:
        raise ValidationError(
            {"category": "Selected category belongs to a different organization."}
        )

    brand = product_fields.get("brand")
    if brand and getattr(brand, "organization_id", None) != organization.id:
        raise ValidationError(
            {"brand": "Selected brand belongs to a different organization."}
        )

    primary = product_fields.get("primary_supplier")
    if primary and getattr(primary, "organization_id", None) != organization.id:
        raise ValidationError(
            {"primary_supplier": "Selected supplier belongs to a different organization."}
        )
    for vendor in product_fields.get("supplier_ids") or []:
        if getattr(vendor, "organization_id", None) != organization.id:
            raise ValidationError(
                {"supplier_ids": "A selected supplier belongs to a different organization."}
            )


_UNSET = object()


def _sync_suppliers(product: Product, suppliers: Any) -> None:
    """
    Other suppliers live on Vendor.products_supplied (product.vendors). The primary
    supplier is always one of them, so a vendor's product list includes it.
    `suppliers` _UNSET means "not sent": keep the other suppliers as they are.
    """
    if suppliers is not _UNSET:
        product.vendors.set(list(suppliers or []))
    if product.primary_supplier_id:
        product.vendors.add(product.primary_supplier_id)
    # The viewset preloads `vendors`; drop that copy so the response shows the new list.
    getattr(product, "_prefetched_objects_cache", {}).pop("vendors", None)


# ---------------------------------------------------------------------------
# SKUs
# ---------------------------------------------------------------------------
SKU_ATTEMPTS = 8
SKU_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L


def _sku_prefix(name: str) -> str:
    """'Coca-Cola 50cl' -> 'CC5', 'Indomie' -> 'IND', '' -> 'PRD'."""
    words = re.findall(r"[A-Za-z0-9]+", (name or "").upper())
    if not words:
        return "PRD"
    prefix = "".join(word[0] for word in words[:3]) if len(words) > 1 else words[0][:3]
    return prefix or "PRD"


def generate_sku(organization: Organization, name: str) -> str:
    """
    A readable SKU unique in the organization: name initials + 6 random characters,
    e.g. 'CC5-7K2Q9M'. Ambiguous characters (0/O, 1/I/L) are left out so it can be
    read aloud or typed from a label.
    """
    from core.applications.business.services import get_settings

    # The business's own prefix (business settings), else the name's initials.
    prefix = get_settings(organization).sku_prefix or _sku_prefix(name)
    for _attempt in range(SKU_ATTEMPTS):
        candidate = f"{prefix}-{''.join(secrets.choice(SKU_ALPHABET) for _ in range(6))}"
        if not Product.objects.filter(organization=organization, sku=candidate).exists():
            return candidate
    return f"{prefix}-{secrets.token_hex(6).upper()}"  # practically unreachable


def _refuse_stock_codes(product_type: str, *, sku: str = "", barcode: str | None = None) -> None:
    """A service, digital or non-stock item can't be given a SKU or barcode: say so, don't drop it silently."""
    errors = {}
    label = ProductTypeChoices(product_type).label.lower()
    if sku:
        errors["sku"] = f"A {label} item has no SKU. Leave it empty."
    if (barcode or "").strip():
        errors["barcode"] = f"A {label} item has no barcode. Leave it empty."
    if errors:
        raise ValidationError(errors)


def _assert_sku_free(organization: Organization, sku: str, *, exclude_pk=None) -> None:
    taken = Product.objects.filter(organization=organization, sku__iexact=sku)
    if exclude_pk is not None:
        taken = taken.exclude(pk=exclude_pk)
    if taken.exists():
        raise ValidationError({"sku": f"A product with SKU '{sku}' already exists in this organization."})


def _save_new_product(product: Product, *, auto_sku: bool) -> None:
    """Save, turning a concurrent SKU clash into a clean error (or a fresh SKU when it was generated)."""
    for _attempt in range(SKU_ATTEMPTS):
        try:
            with transaction.atomic():
                product.save()
            return
        except IntegrityError:
            if not auto_sku:
                raise ValidationError(
                    {"sku": f"A product with SKU '{product.sku}' already exists in this organization."}
                ) from None
            product.sku = generate_sku(product.organization, product.name)
    raise ValidationError({"sku": "Couldn't generate a unique SKU. Please enter one."})


def _sync_batches_and_variants(
    product: Product, relations: ProductRelationsInput, *, is_create: bool
) -> None:
    if relations.batches is not None:
        for batch_data in relations.batches:
            batch_number = batch_data.get("batch_number")
            if not is_create and batch_number:
                ProductBatch.objects.update_or_create(
                    product=product,
                    batch_number=batch_number,
                    defaults=batch_data,
                )
            else:
                ProductBatch.objects.create(product=product, **batch_data)

    if relations.variants is not None:
        for raw in relations.variants:
            var_data = dict(raw)
            options = var_data.pop("options", None)  # resolved by the variant serializer
            var_sku = var_data.get("sku")
            if not is_create and var_sku:
                variant, _ = ProductVariant.objects.update_or_create(
                    product=product,
                    sku=var_sku,
                    defaults=var_data,
                )
            else:
                variant = ProductVariant.objects.create(product=product, **var_data)
            apply_options(variant, options)


def _sync_discounts_and_units(
    product: Product, relations: ProductRelationsInput, *, is_create: bool
) -> None:
    if relations.bulk_discounts is not None:
        # A rule's unit must be one the product sells in, after this save's conversions.
        if relations.unit_conversions is not None:
            conversion_units = {c.get("unit_name") for c in relations.unit_conversions}
        elif is_create:
            conversion_units = set()
        else:
            conversion_units = set(product.unit_conversions.values_list("unit_name", flat=True))
        validate_bulk_rules(product, list(relations.bulk_discounts), conversion_units)
        if not is_create:
            product.bulk_discounts.all().delete()
        for discount_data in relations.bulk_discounts:
            ProductBulkDiscount.objects.create(product=product, **discount_data)

    if relations.unit_conversions is not None:
        # Same kind of unit (or packaging), bigger than the base unit, fixed factors filled in.
        conversions = validate_conversions(product.unit_of_measurement, list(relations.unit_conversions))
        if not is_create:
            product.unit_conversions.all().delete()
        for unit_data in conversions:
            ProductUnitConversion.objects.create(product=product, **unit_data)
    elif not is_create and getattr(product, "_base_unit_changed", False):
        # The base unit changed but the conversions weren't resent: they must still fit it.
        existing = [{"unit_name": c.unit_name, "multiplier": c.multiplier} for c in product.unit_conversions.all()]
        try:
            validate_conversions(product.unit_of_measurement, existing)
        except ValidationError:
            raise ValidationError({
                "unit_of_measurement": (
                    "This product's other units don't fit the new base unit. Send `unit_conversions` "
                    "updated for it in the same request."
                ),
            }) from None


def _sync_product_nested_relations(
    product: Product, relations: ProductRelationsInput, *, is_create: bool
) -> None:
    _sync_batches_and_variants(product, relations, is_create=is_create)
    _sync_discounts_and_units(product, relations, is_create=is_create)


@transaction.atomic
def create_product(
    *,
    organization: Organization,
    created_by: User,
    relations: ProductRelationsInput | None = None,
    **product_fields: Any,
) -> Product:
    """
    Creates a new Product and coordinates associated nested items and opening stock.
    Enforces active subscription standing and reserves product quota server-side.
    """
    ensure_subscription_active(organization)

    resolved_relations = relations or ProductRelationsInput(
        quantity_in_stock=product_fields.pop("quantity_in_stock", 0),
        warehouse=product_fields.pop("warehouse", None),
        batches=product_fields.pop("batches", None),
        bulk_discounts=product_fields.pop("bulk_discounts", None),
        unit_conversions=product_fields.pop("unit_conversions", None),
        variants=product_fields.pop("variants", None),
        opening_rows=product_fields.pop("opening_rows", None),
    )

    _validate_product_permissions(
        user=created_by,
        organization=organization,
        relations=resolved_relations,
        product_fields=product_fields,
    )
    _validate_product_tenant_references(organization, product_fields)
    suppliers = product_fields.pop("supplier_ids", _UNSET)

    if resolved_relations.quantity_in_stock > 0 and not resolved_relations.warehouse:
        raise ValidationError(
            {"warehouse": "Warehouse is required when opening stock is specified."}
        )

    if (
        resolved_relations.warehouse
        and getattr(resolved_relations.warehouse, "organization_id", None)
        != organization.id
    ):
        raise ValidationError(
            {"warehouse": "Selected warehouse belongs to a different organization."}
        )

    sku = (product_fields.pop("sku", "") or "").strip()
    product_type = product_fields.get("product_type") or ProductTypeChoices.PHYSICAL
    if product_type in NO_STOCK_CODE_TYPES:
        # Services, digital and non-stock items have nothing to count or scan.
        _refuse_stock_codes(product_type, sku=sku, barcode=product_fields.get("barcode"))
        product_fields["barcode"] = None
        auto_sku = False
        sku_value = None
    else:
        business = get_business_settings(organization)
        auto_sku = not sku and business.auto_generate_sku
        if sku:
            _assert_sku_free(organization, sku)
        # With automatic SKUs switched off (business settings), a product without one stays without.
        sku_value = sku or (generate_sku(organization, product_fields.get("name", "")) if auto_sku else None)
        if "minimum_stock_level" not in product_fields:
            product_fields["minimum_stock_level"] = business.default_minimum_stock_level
    opening_rows = list(resolved_relations.opening_rows or [])
    if opening_rows and resolved_relations.quantity_in_stock > 0:
        raise ValidationError({"opening_stock_rows": "Send opening_stock_rows or quantity_in_stock, not both."})
    variant_skus = {v.get("sku") for v in resolved_relations.variants or [] if v.get("sku")}
    rows_total = check_opening_rows(
        opening_rows,
        track_inventory=product_fields.get("track_inventory", True) and product_type not in NO_STOCK_CODE_TYPES,
        track_batches=bool(product_fields.get("track_batches", False)),
        variant_skus=variant_skus or None,
    )
    for row in opening_rows:
        if getattr(row.warehouse, "organization_id", None) != organization.id:
            raise ValidationError({"opening_stock_rows": "A branch belongs to a different organization."})

    # `opening_stock` records what the product started with; it always matches the ledger entries below.
    product_fields["opening_stock"] = rows_total or resolved_relations.quantity_in_stock

    product = Product(
        organization=organization,
        created_by=created_by,
        sku=sku_value,
        **product_fields,
    )
    product.clean()
    _save_new_product(product, auto_sku=auto_sku)

    _sync_product_nested_relations(product, resolved_relations, is_create=True)
    _sync_suppliers(product, suppliers)

    if resolved_relations.quantity_in_stock > 0 and resolved_relations.warehouse:
        create_opening_stock(
            StockTarget(product=product),
            warehouse=resolved_relations.warehouse,
            quantity=resolved_relations.quantity_in_stock,
            user=created_by,
        )
    if opening_rows:
        apply_opening_rows(product, opening_rows, user=created_by)

    consume_usage(organization, UsageMetric.PRODUCTS)
    return product


@transaction.atomic
def update_product(
    *,
    product: Product,
    user: User,
    relations: ProductRelationsInput | None = None,
    **product_fields: Any,
) -> Product:
    """
    Updates a Product and synchronizes nested relations (batches, discounts, conversions, variants).
    Enforces server-side permission checks for costs and selling prices.
    """
    organization = product.organization

    resolved_relations = relations or ProductRelationsInput(
        batches=product_fields.pop("batches", None),
        bulk_discounts=product_fields.pop("bulk_discounts", None),
        unit_conversions=product_fields.pop("unit_conversions", None),
        variants=product_fields.pop("variants", None),
    )

    _validate_product_permissions(
        user=user,
        organization=organization,
        relations=resolved_relations,
        product_fields=product_fields,
        existing_product=product,
    )
    _validate_product_tenant_references(organization, product_fields)
    suppliers = product_fields.pop("supplier_ids", _UNSET)

    product_fields.pop("opening_stock", None)  # history: set once at creation
    new_type = product_fields.get("product_type") or product.product_type
    if new_type in NO_STOCK_CODE_TYPES:
        # Becoming (or staying) a service / digital / non-stock item: no SKU, no barcode.
        _refuse_stock_codes(
            new_type,
            sku=(product_fields.get("sku") or "").strip(),
            barcode=product_fields.get("barcode"),
        )
        product_fields["sku"] = None
        product_fields["barcode"] = None
    elif "sku" in product_fields:
        sku = (product_fields["sku"] or "").strip()
        if not sku:
            raise ValidationError({"sku": "SKU can't be empty."})
        if sku != product.sku:
            _assert_sku_free(organization, sku, exclude_pk=product.pk)
        product_fields["sku"] = sku
    elif not product.sku:
        # A service turned into a physical product: it now needs a SKU.
        product_fields["sku"] = generate_sku(organization, product_fields.get("name") or product.name)

    product._base_unit_changed = (
        "unit_of_measurement" in product_fields
        and product_fields["unit_of_measurement"] != product.unit_of_measurement
    )
    for attr, value in product_fields.items():
        setattr(product, attr, value)
    product.clean()
    product.save()

    _sync_product_nested_relations(product, resolved_relations, is_create=False)
    _sync_suppliers(product, suppliers)

    return product


@transaction.atomic
def archive_product(
    product: Product | None = None,
    user: User | None = None,
    *,
    reason: str = "",
    **kwargs: Any,
) -> Product:
    """
    Soft-archives a product, releases its quota slot, and records an audit event (PRD §44).
    Retains inventory and transaction history while retiring it from active sale.
    """
    if product is None:
        product = kwargs.get("product")
    if user is None:
        user = kwargs.get("user")
    if not reason and "reason" in kwargs:
        reason = kwargs["reason"]

    if user and not has_org_permission(
        user, product.organization, PermissionCode.ARCHIVE_PRODUCT
    ):
        raise PermissionDenied(
            "You do not have permission to archive products in this organization."
        )

    was_active = product.status != ProductStatusChoices.ARCHIVED
    product.status = ProductStatusChoices.ARCHIVED
    update_fields = ["status", "updated_at"]
    if was_active:
        # Archiving an already-archived product keeps the original who/when/why.
        product.archived_at = timezone.now()
        product.archived_by = user
        product.archive_reason = (reason or "")[:255]
        update_fields += ["archived_at", "archived_by", "archive_reason"]
    product.save(update_fields=update_fields)

    if was_active:
        release_usage(product.organization, UsageMetric.PRODUCTS)

    if user:
        audit_record(
            action=AuditAction.PRODUCT_ARCHIVED,
            organization=product.organization,
            actor=user,
            resource=product,
            reason=reason or "Product archived.",
        )
    return product


@transaction.atomic
def restore_product(
    product: Product | None = None,
    user: User | None = None,
    **kwargs: Any,
) -> Product:
    """
    Restores an archived product to active status, enforcing plan limits and recording audit event (PRD §44).
    """
    if product is None:
        product = kwargs.get("product")
    if user is None:
        user = kwargs.get("user")

    if user and not has_org_permission(
        user, product.organization, PermissionCode.EDIT_PRODUCT
    ):
        raise PermissionDenied(
            "You do not have permission to restore products in this organization."
        )

    ensure_subscription_active(product.organization)

    was_archived = product.status == ProductStatusChoices.ARCHIVED
    if was_archived:
        consume_usage(product.organization, UsageMetric.PRODUCTS)

    product.status = ProductStatusChoices.ACTIVE
    product.archived_at = None
    product.archived_by = None
    product.archive_reason = ""
    product.save(update_fields=["status", "archived_at", "archived_by", "archive_reason", "updated_at"])

    if user:
        audit_record(
            action=AuditAction.PRODUCT_RESTORED,
            organization=product.organization,
            actor=user,
            resource=product,
        )
    return product


@transaction.atomic
def delete_product(*, product: Product, user: User) -> None:
    """
    Hard-deletes a product, ensuring permissions and releasing its slot if active.
    """
    if not has_org_permission(
        user, product.organization, PermissionCode.DELETE_PRODUCT
    ):
        raise PermissionDenied(
            "You do not have permission to delete products in this organization."
        )

    was_active = product.status != ProductStatusChoices.ARCHIVED
    product.delete()
    if was_active:
        release_usage(product.organization, UsageMetric.PRODUCTS)


def create_category(
    *, organization: Organization, name: str, description: str = ""
) -> Category:
    """
    Creates a new category for the organization, write-gated by active subscription.
    """
    ensure_subscription_active(organization)
    return Category.objects.create(
        organization=organization, name=name, description=description
    )


def create_brand(*, organization: Organization, name: str) -> Brand:
    """
    Creates a new brand for the organization, write-gated by active subscription.
    """
    ensure_subscription_active(organization)
    return Brand.objects.create(organization=organization, name=name)


def unit_display_name(product: Any, unit_name: str | None) -> str:
    """The business's own name for one of the product's extra units, or "" (show the standard label)."""
    if not unit_name or unit_name == getattr(product, "unit_of_measurement", None):
        return ""
    if "unit_conversions" in getattr(product, "_prefetched_objects_cache", {}):
        conversion = next((c for c in product.unit_conversions.all() if c.unit_name == unit_name), None)
    else:
        conversion = product.unit_conversions.filter(unit_name=unit_name).only("display_name").first()
    return (conversion.display_name or "") if conversion is not None else ""


def get_unit_multiplier(product: Any, unit_name: str) -> Decimal:
    """
    Calculate how many base units one `unit_name` represents.
    If unit_name matches the product's base unit_of_measurement, returns 1.000.
    Otherwise queries product.unit_conversions.
    Raises ValueError if no conversion exists for the specified unit.
    """
    if unit_name == getattr(product, "unit_of_measurement", None):
        return Decimal("1.000")
    if "unit_conversions" in getattr(product, "_prefetched_objects_cache", {}):
        # Prefetched (e.g. pricing a whole cart): no query per line.
        conversion = next((c for c in product.unit_conversions.all() if c.unit_name == unit_name), None)
    else:
        conversion = product.unit_conversions.filter(unit_name=unit_name).first()
    if conversion is None:
        raise ValueError(
            f"Product '{getattr(product, 'name', product)}' has no unit conversion for '{unit_name}'.",
        )
    return Decimal(str(conversion.multiplier))


def resolve_or_create_product_batch(
    *,
    product: Any,
    batch_id: Any = None,
    batch_number: str | None = None,
    expiry_date: Any = None,
    cost_price: Decimal | None = None,
) -> ProductBatch | None:
    """
    Resolves an existing ProductBatch by ID or creates/updates one by batch_number
    for goods receipt (UI Page 19: Batch No. & Expiry Date).
    """
    if batch_id:
        batch = ProductBatch.objects.filter(pk=batch_id, product=product).first()
        if batch is None:
            raise ValidationError(
                {
                    "batch": f"Batch '{batch_id}' does not belong to product '{product.name}'."
                }
            )
        if expiry_date and batch.expiry_date != expiry_date:
            batch.expiry_date = expiry_date
            batch.save(update_fields=["expiry_date", "updated_at"])
        return batch

    cleaned_number = (batch_number or "").strip()
    if cleaned_number:
        defaults: dict[str, Any] = {}
        if expiry_date is not None:
            defaults["expiry_date"] = expiry_date
        if cost_price is not None:
            defaults["cost_price"] = cost_price
        batch, _ = ProductBatch.objects.update_or_create(
            product=product,
            batch_number=cleaned_number,
            defaults=defaults,
        )
        return batch

    return None


# ---------------------------------------------------------------------------
# Product images
# ---------------------------------------------------------------------------
MAX_IMAGES_PER_PRODUCT = 10


def _lock_product(product: Product) -> None:
    """Serialize image changes on one product (primary flag, count limit, ordering)."""
    Product.objects.select_for_update(no_key=True).filter(pk=product.pk).first()  # no_key: sales of it are not blocked


def _delete_file_after_commit(field_file) -> None:
    storage, name = field_file.storage, field_file.name
    if name:
        transaction.on_commit(lambda: storage.delete(name))


@transaction.atomic
def add_product_image(*, product: Product, image, is_primary: bool = False,
                      sort_order: int | None = None) -> ProductImage:
    """
    Attach an image. The product's first image is always primary; making a new
    image primary demotes the previous one. At most MAX_IMAGES_PER_PRODUCT.
    """
    _lock_product(product)
    images = ProductImage.objects.filter(product=product)
    count = images.count()
    if count >= MAX_IMAGES_PER_PRODUCT:
        raise ValidationError({"image": f"A product can have at most {MAX_IMAGES_PER_PRODUCT} images. "
                                        "Delete one first."})
    is_primary = is_primary or count == 0
    if is_primary:
        images.filter(is_primary=True).update(is_primary=False)
    if sort_order is None:
        last = images.order_by("-sort_order").values_list("sort_order", flat=True).first()
        sort_order = 0 if last is None else last + 1
    return ProductImage.objects.create(product=product, image=image, is_primary=is_primary, sort_order=sort_order)


@transaction.atomic
def update_product_image(*, image: ProductImage, is_primary: bool | None = None,
                         sort_order: int | None = None) -> ProductImage:
    """Make an image primary and/or move it. To change the primary, mark another one primary."""
    _lock_product(image.product)
    image.refresh_from_db()
    fields = []
    if is_primary is True and not image.is_primary:
        ProductImage.objects.filter(product_id=image.product_id, is_primary=True).update(is_primary=False)
        image.is_primary = True
        fields.append("is_primary")
    elif is_primary is False and image.is_primary:
        raise ValidationError({"is_primary": "A product always has a main image. Mark another image as main instead."})
    if sort_order is not None and sort_order != image.sort_order:
        image.sort_order = sort_order
        fields.append("sort_order")
    if fields:
        image.save(update_fields=[*fields, "updated_at"])
    return image


@transaction.atomic
def delete_product_image(*, image: ProductImage) -> None:
    """Remove an image (and its file, once committed). Deleting the main image promotes the next one."""
    _lock_product(image.product)
    was_primary = image.is_primary
    product_id = image.product_id
    _delete_file_after_commit(image.image)
    image.delete()
    if was_primary:
        successor = ProductImage.objects.filter(product_id=product_id).order_by("sort_order", "-created_at").first()
        if successor is not None:
            successor.is_primary = True
            successor.save(update_fields=["is_primary", "updated_at"])
