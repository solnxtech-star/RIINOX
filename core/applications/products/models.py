import uuid
from decimal import Decimal

import auto_prefetch
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F
from django.db.models import Q
from django.db.models.functions import Upper
from django.utils.translation import gettext_lazy as _

from core.applications.products.queryset import (
    BrandManager,
    CategoryManager,
    ProductManager,
    ProductVariantManager,
)
from pgvector.django import VectorField

from core.helper.enums import BulkDiscountTypeChoices
from core.helper.enums import ProductStatusChoices
from core.helper.enums import ProductTypeChoices
from core.helper.enums import TaxConfigChoices
from core.helper.enums import UnitOfMeasureChoices
from core.helper.enums import UsersRole
from core.helper.media import MediaHelper
from core.helper.models import TimeBasedModel


class Category(TimeBasedModel):
    """Product category, scoped per organization."""

    organization = auto_prefetch.ForeignKey(
        "users.Organization",
        on_delete=models.CASCADE,
        related_name="product_categories",
        help_text=_("Organization this category belongs to."),
    )
    name = models.CharField(
        _("Category Name"),
        max_length=150,
        help_text=_("Display name of the category, e.g. 'Beverages'."),
    )
    description = models.TextField(
        blank=True,
        null=True,
        help_text=_("Optional longer description of what belongs in this category."),
    )
    is_active = models.BooleanField(
        default=True,
        help_text=_("Inactive categories are hidden from product-creation pickers."),
    )
    objects = CategoryManager()

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Category")
        verbose_name_plural = _("Categories")
        unique_together = ("organization", "name")
        ordering = ["name"]

    def __str__(self):
        if hasattr(self, "organization") and self.organization:
            return f"{self.name} ({self.organization.name})"
        return self.name


class Brand(TimeBasedModel):
    """Product brand, scoped per organization."""

    organization = auto_prefetch.ForeignKey(
        "users.Organization",
        on_delete=models.CASCADE,
        related_name="brands",
        help_text=_("Organization this brand belongs to."),
    )
    name = models.CharField(
        _("Brand Name"),
        max_length=150,
        help_text=_("Manufacturer or brand name, e.g. 'Dangote'."),
    )
    is_active = models.BooleanField(
        default=True,
        help_text=_("Inactive brands are hidden from product-creation pickers."),
    )
    objects = BrandManager()

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Brand")
        verbose_name_plural = _("Brands")
        unique_together = ("organization", "name")
        ordering = ["name"]

    def __str__(self):
        if hasattr(self, "organization") and self.organization:
            return f"{self.name} ({self.organization.name})"
        return self.name


class StarterCatalogRecord(TimeBasedModel):
    """
    Marks that an organization has received the starter categories and brands of
    one business type (products/catalog.py). It is what makes the starter catalog
    a one-time gift: once recorded, the seed never touches that pair again, so
    categories the organization renamed or deleted never come back.
    """

    organization = auto_prefetch.ForeignKey(
        "users.Organization",
        on_delete=models.CASCADE,
        related_name="starter_catalog_records",
    )
    business_type = auto_prefetch.ForeignKey(
        "users.BusinessType",
        on_delete=models.PROTECT,
        related_name="starter_catalog_records",
    )
    categories_added = models.PositiveIntegerField(default=0)
    brands_added = models.PositiveIntegerField(default=0)

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Starter catalog record")
        verbose_name_plural = _("Starter catalog records")
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "business_type"], name="unique_starter_catalog_per_business_type"
            ),
        ]

    def __str__(self):
        return f"{self.organization_id}: {self.business_type_id}"


class Product(TimeBasedModel):
    """
    Core product/SKU record (PRD §6).

    Pricing split matters (PRD §7): `purchase_cost` and `vendor_sale_cost`
    are Admin-only fields and must never be exposed to Staff-facing
    serializers. `customer_sale_price` is the only price Staff may view.

    `current_stock` is intentionally NOT an editable field. It is a
    denormalized read cache maintained exclusively by
    `inventory.services.InventoryService` from the `InventoryTransaction`
    ledger, which is the actual source of truth (PRD §8, §9). Nothing —
    not even Admin — should write to it directly through a serializer;
    doing so is exactly the "silent stock change" the PRD forbids.
    """

    organization = auto_prefetch.ForeignKey(
        "users.Organization",
        on_delete=models.CASCADE,
        related_name="products",
        help_text=_("Organization this product belongs to."),
    )
    name = models.CharField(
        _("Product Name"),
        max_length=255,
        help_text=_("Customer-facing product name."),
    )
    sku = models.CharField(
        _("SKU"),
        max_length=100,
        null=True,
        blank=True,
        db_index=True,
        help_text=_(
            "Internal stock-keeping unit code, unique within the organization. Empty (null) for "
            "services, digital and non-stock items, which have no stock to keep."
        ),
    )
    barcode = models.CharField(
        _("Barcode / QR Code"),
        max_length=100,
        blank=True,
        null=True,
        db_index=True,
        help_text=_("Scannable barcode or QR payload used for quick lookup (PRD §35)."),
    )
    category = auto_prefetch.ForeignKey(
        "products.Category",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="products",
        help_text=_("Category this product is grouped under."),
    )
    brand = auto_prefetch.ForeignKey(
        "products.Brand",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="products",
        help_text=_("Manufacturer/brand of this product, if applicable."),
    )
    description = models.TextField(
        blank=True,
        null=True,
        help_text=_("Longer product description shown to staff and customers."),
    )
    quality_grade = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        help_text=_("Free-form product quality/grade label, e.g. 'Grade A'."),
    )
    unit_of_measurement = models.CharField(
        max_length=10,
        choices=UnitOfMeasureChoices.choices,
        default=UnitOfMeasureChoices.PIECE,
        help_text=_("Unit stock quantities for this product are counted in."),
    )
    product_type = models.CharField(
        max_length=20,
        choices=ProductTypeChoices.choices,
        default=ProductTypeChoices.PHYSICAL,
        help_text=_("Type of product (e.g., Physical, Service, Digital)."),
    )
    tax_config = models.CharField(
        max_length=20,
        choices=TaxConfigChoices.choices,
        default=TaxConfigChoices.TAXABLE,
        help_text=_("Tax configuration for this product."),
    )
    tax_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        blank=True,
        null=True,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))],
        help_text=_(
            "Percentage tax rate for this product, overriding the organization's default. "
            "Leave empty to use the organization's default_tax_rate."
        ),
    )
    tax_category = auto_prefetch.ForeignKey(
        "business.TaxCategory",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="products",
        help_text=_("Shared tax scheme. When set, it wins over tax_config and tax_rate."),
    )
    track_inventory = models.BooleanField(
        default=True,
        help_text=_("Whether to enforce inventory ledger tracking for this product."),
    )
    track_batches = models.BooleanField(
        default=False,
        help_text=_("Whether to enforce batch tracking requirements for this product."),
    )
    @property
    def primary_image_url(self):
        primary_image = self.images.filter(is_primary=True).first()
        if primary_image and primary_image.image:
            return primary_image.image.url
        return None
    # Admin-only pricing — never serialize these to Staff.
    purchase_cost = models.DecimalField(
        _("Purchase Cost"),
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text=_("Admin-only. What the business pays the vendor per unit."),
    )
    vendor_sale_cost = models.DecimalField(
        _("Vendor Sale Cost"),
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text=_("Admin-only. Cost basis used for vendor-facing terms."),
    )

    # Staff-visible price.
    customer_sale_price = models.DecimalField(
        _("Customer Sale Price"),
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text=_("Price charged to customers. Visible to Staff but not editable by them."),
    )

    minimum_stock_level = models.PositiveIntegerField(
        default=0,
        help_text=_("Triggers LOW_STOCK notifications when on-hand quantity reaches this."),
    )
    low_stock_alert_unit = models.CharField(
        max_length=50,
        choices=UnitOfMeasureChoices.choices,
        blank=True,
        null=True,
        help_text=_("The unit for the low stock alert (e.g. 'carton'). If not set, defaults to base unit."),
    )
    opening_stock = models.PositiveIntegerField(
        default=0,
        help_text=_("Stock quantity recorded when the product was first created."),
    )
    @property
    def current_stock(self):
        """
        Dynamically computed from Inventory records to ensure
        Inventory is the strict single source of truth.
        """
        return sum(inv.quantity for inv in self.inventory_records.all())


    status = models.CharField(
        max_length=20,
        choices=ProductStatusChoices.choices,
        default=ProductStatusChoices.ACTIVE,
        help_text=_("Lifecycle status. Archived/discontinued products stay visible in historical records."),
    )
    archived_at = models.DateTimeField(
        null=True, blank=True, editable=False,
        help_text=_("When the product was last archived. Cleared on restore."),
    )
    archived_by = auto_prefetch.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True, editable=False,
        related_name="+",
        help_text=_("Who last archived the product. Cleared on restore."),
    )
    archive_reason = models.CharField(
        max_length=255, blank=True, default="", editable=False,
        help_text=_("Why the product was archived. Cleared on restore."),
    )
    primary_supplier = auto_prefetch.ForeignKey(
        "vendors.Vendor",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="primary_products",
        help_text=_("The vendor this product is usually bought from. Other suppliers: Vendor.products_supplied."),
    )
    created_by = auto_prefetch.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_products",
        limit_choices_to=Q(
            memberships__role__slug__in=[
                UsersRole.OWNER,
                UsersRole.ADMIN,
            ]
        ),
    )
    objects = ProductManager()

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Product")
        verbose_name_plural = _("Products")
        unique_together = ("organization", "sku")
        ordering = ["name"]
        indexes = [
            # The product list: one organization, sorted by name.
            models.Index(fields=["organization", "name"], name="product_org_name_idx"),
            # Case-insensitive SKU check on every create/update (sku__iexact compares UPPER(sku)).
            models.Index(F("organization"), Upper("sku"), name="product_org_sku_upper_idx"),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if (
            self.category_id
            and self.organization_id
            and getattr(self.category, "organization_id", None) != self.organization_id
        ):
            errors["category"] = _("Selected category belongs to a different organization.")

        if (
            self.brand_id
            and self.organization_id
            and getattr(self.brand, "organization_id", None) != self.organization_id
        ):
            errors["brand"] = _("Selected brand belongs to a different organization.")

        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f"{self.name} ({self.sku})" if self.sku else self.name

    @property
    def has_stock_codes(self) -> bool:
        """Whether this product carries a SKU and barcode (see NO_STOCK_CODE_TYPES)."""
        return self.product_type not in NO_STOCK_CODE_TYPES


# Product types with nothing physical to count or scan: no SKU and no barcode.
NO_STOCK_CODE_TYPES = frozenset({
    ProductTypeChoices.SERVICE,
    ProductTypeChoices.DIGITAL,
    ProductTypeChoices.NON_STOCK,
})


class ProductImage(TimeBasedModel):
    product = auto_prefetch.ForeignKey(
        "products.Product",
        on_delete=models.CASCADE,
        related_name="images",
    )

    image = models.ImageField(
        upload_to=MediaHelper.get_image_upload_path,
    )
    # Size in bytes, recorded at upload (storage accounting reads this instead of asking the
    # file storage over the network). NULL for files uploaded before it existed.
    image_size = models.BigIntegerField(null=True, blank=True, editable=False)

    is_primary = models.BooleanField(
        default=False,
        help_text=_("Whether this is the primary image for the product."),
    )

    sort_order = models.PositiveIntegerField(
        default=0,
        help_text=_("Controls the display order of product images."),
    )

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Product Image")
        verbose_name_plural = _("Product Images")
        ordering = ["sort_order", "-created_at"]

    def __str__(self):
        return f"{self.product.name} - Image"


class ProductImageEmbedding(TimeBasedModel):
    """
    What a product photo looks like, as numbers, for search by photo (products.image_search).
    One per photo, made in the background on upload. `organization` and `product` are
    copied here so a search filters one organization's rows with an index, without joins.
    """

    image = models.OneToOneField(ProductImage, on_delete=models.CASCADE, related_name="embedding")
    product = auto_prefetch.ForeignKey(Product, on_delete=models.CASCADE, related_name="image_embeddings")
    organization = auto_prefetch.ForeignKey(
        "users.Organization", on_delete=models.CASCADE, related_name="image_embeddings"
    )
    vector = VectorField(dimensions=1000)
    model_version = models.CharField(max_length=40, help_text=_("Which model made the vector; searches compare like with like."))

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Product Image Embedding")
        verbose_name_plural = _("Product Image Embeddings")
        indexes = [
            models.Index(fields=["organization", "model_version"], name="image_embedding_org_idx"),
        ]

    def __str__(self):
        return f"{self.product_id} / {self.image_id} ({self.model_version})"


class ProductAttribute(TimeBasedModel):
    """
    A way products vary, defined once per organization (e.g. "Size", "Colour"), with a
    fixed list of options. Variants pick one option per attribute, so the product form
    shows dropdowns instead of free text, and "Red / L" is spelled the same everywhere.
    """

    organization = auto_prefetch.ForeignKey(
        "users.Organization", on_delete=models.CASCADE, related_name="product_attributes"
    )
    name = models.CharField(max_length=60, help_text=_("E.g. 'Size', 'Colour', 'Volume'."))
    sort_order = models.PositiveSmallIntegerField(default=0, help_text=_("Order in forms and variant names."))

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Product Attribute")
        verbose_name_plural = _("Product Attributes")
        ordering = ["sort_order", "name"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "name"], name="product_attribute_unique_name"),
        ]

    def __str__(self):
        return self.name


class AttributeOption(TimeBasedModel):
    """One allowed value of an attribute (e.g. "M" for Size). Can't be deleted while a variant uses it."""

    attribute = auto_prefetch.ForeignKey(ProductAttribute, on_delete=models.CASCADE, related_name="options")
    value = models.CharField(max_length=60, help_text=_("E.g. 'M', 'Red', '50cl'."))
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Attribute Option")
        verbose_name_plural = _("Attribute Options")
        ordering = ["sort_order", "value"]
        constraints = [
            models.UniqueConstraint(fields=["attribute", "value"], name="attribute_option_unique_value"),
        ]

    def __str__(self):
        return f"{self.attribute.name}: {self.value}"


class ProductVariant(TimeBasedModel):
    """
    A specific variant of a product (e.g., "Size L, Color Red").
    """

    product = auto_prefetch.ForeignKey(
        "products.Product",
        on_delete=models.CASCADE,
        related_name="variants",
        help_text=_("Product this variant belongs to."),
    )
    name = models.CharField(
        _("Variant Name"),
        max_length=255,
        help_text=_("Name/description of this variant (e.g. 'Red / Large')."),
    )
    sku = models.CharField(
        _("Variant SKU"),
        max_length=100,
        blank=True,
        null=True,
        db_index=True,
        help_text=_("Optional specific SKU for this variant."),
    )
    barcode = models.CharField(
        _("Variant Barcode / QR Code"),
        max_length=100,
        blank=True,
        null=True,
        db_index=True,
        help_text=_("Optional specific barcode for this variant."),
    )

    # Optional price overrides
    purchase_cost = models.DecimalField(
        _("Purchase Cost Override"),
        max_digits=12,
        decimal_places=2,
        blank=True,
        null=True,
        help_text=_("Admin-only. Override what the business pays the vendor per unit."),
    )
    customer_sale_price = models.DecimalField(
        _("Customer Sale Price Override"),
        max_digits=12,
        decimal_places=2,
        blank=True,
        null=True,
        help_text=_("Override the price charged to customers for this specific variant."),
    )

    is_active = models.BooleanField(
        default=True,
        help_text=_("Whether this variant is active and available."),
    )
    options = models.ManyToManyField(
        AttributeOption,
        blank=True,
        related_name="variants",
        help_text=_("At most one option per attribute (e.g. Size: L, Colour: Red)."),
    )
    objects = ProductVariantManager()

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Product Variant")
        verbose_name_plural = _("Product Variants")
        unique_together = ("product", "sku")
        ordering = ["product", "name"]

    def __str__(self):
        return f"{self.product.name} - {self.name}"


class ProductBulkDiscount(TimeBasedModel):
    """
    Bulk purchase discount rules for a specific product, applied automatically when
    a sale, cart or invoice line qualifies (products.bulk_discounts).
    e.g. Buy 4 or more cartons, get NGN 500 off the line.
    """
    product = auto_prefetch.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="bulk_discounts"
    )
    unit_name = models.CharField(
        max_length=10,
        choices=UnitOfMeasureChoices.choices,
        null=True,
        blank=True,
        help_text=_("The selling unit the quantity is counted in (e.g. 'carton'). Empty = the base unit."),
    )
    min_quantity = models.PositiveIntegerField(
        help_text=_("Minimum quantity, in this rule's unit, that triggers the discount.")
    )
    discount_type = models.CharField(
        max_length=12,
        choices=BulkDiscountTypeChoices.choices,
        default=BulkDiscountTypeChoices.PER_UNIT,
        help_text=_("per_unit: amount off each unit; line_total: amount off the line once; percent: % off."),
    )
    discount_amount = models.DecimalField(
        max_digits=12, decimal_places=2,
        help_text=_("NGN amount (per_unit, line_total) or percentage 0-100 (percent).")
    )

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Product Bulk Discount")
        verbose_name_plural = _("Product Bulk Discounts")
        ordering = ["min_quantity"]

    def __str__(self):
        unit = self.unit_name or "base unit"
        return f"Buy {self.min_quantity}+ {unit} get {self.discount_amount} off ({self.discount_type})"


class ProductUnitConversion(TimeBasedModel):
    """
    Maps alternative units (e.g. Carton) to the base Unit of Measure (e.g. Pieces).
    """
    product = auto_prefetch.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="unit_conversions"
    )
    unit_name = models.CharField(
        max_length=10,
        choices=UnitOfMeasureChoices.choices,
        help_text=_("Name of the alternative unit, e.g. 'carton'.")
    )
    # The business's own wording for this unit, shown instead of the standard label
    # (e.g. unit 'tray' shown as "Display tray (12 sachets)"). The unit itself stays
    # from the fixed list, so stock, reports and imports are unaffected.
    display_name = models.CharField(
        max_length=60,
        blank=True,
        default="",
        help_text=_("Optional name shown for this unit, e.g. 'Display tray (12 sachets)'."),
    )
    multiplier = models.DecimalField(
        max_digits=10, decimal_places=3,
        help_text=_("Multiplier against the base unit. E.g. if base is Pieces and unit is Carton of 12, multiplier is 12.")
    )
    price_override = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text=_("Optional specific selling price for this unit, overriding the multiplier math.")
    )

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Product Unit Conversion")
        verbose_name_plural = _("Product Unit Conversions")
        unique_together = ("product", "unit_name")

    def __str__(self):
        return f"{self.unit_name} ({self.multiplier}x)"

    @property
    def effective_price(self):
        """
        What ONE of this unit sells for: its own price if set, else the product's base
        price x multiplier (a carton of 12 at 100 each = 1,200). The single pricing rule
        for converted units: sales, carts and invoices all use it.
        """
        from decimal import ROUND_HALF_UP, Decimal

        if self.price_override is not None:
            return self.price_override
        base = self.product.customer_sale_price
        if base is None or self.multiplier is None:
            return None
        return (Decimal(str(base)) * Decimal(str(self.multiplier))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class ProductBatch(TimeBasedModel):
    """
    Tracking batches for perishable or specifically priced goods.
    """
    product = auto_prefetch.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="batches"
    )
    batch_number = models.CharField(
        max_length=100, db_index=True, blank=True,
        help_text=_("Identifier for the batch. Auto-generated if left blank.")
    )
    expiry_date = models.DateField(
        null=True, blank=True,
        help_text=_("Optional expiry date for this batch.")
    )
    cost_price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text=_("Optional batch-specific cost price.")
    )
    selling_price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text=_("Optional batch-specific selling price.")
    )

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Product Batch")
        verbose_name_plural = _("Product Batches")
        unique_together = ("product", "batch_number")

    def __str__(self):
        return f"{self.product.name} - Batch {self.batch_number}"

    def save(self, *args, **kwargs):
        if not self.batch_number:
            self.batch_number = f"BCH-{uuid.uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)


# ---------------------------------------------------------------------------
# Product import (products.importer): one row per real import, and the photo queue.
# ---------------------------------------------------------------------------
class ProductImportStatus(models.TextChoices):
    QUEUED = "queued", _("Queued")  # waiting for the background worker
    RUNNING = "running", _("Running")
    COMPLETED = "completed", _("Completed")
    FAILED = "failed", _("Failed")  # nothing was imported; `error` / `report` say why


class ProductImport(TimeBasedModel):
    """An import of a spreadsheet of products: its options, outcome and report. Kept as history."""

    organization = auto_prefetch.ForeignKey(
        "users.Organization", on_delete=models.CASCADE, related_name="product_imports"
    )
    created_by = auto_prefetch.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    file_name = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=20, choices=ProductImportStatus, default=ProductImportStatus.QUEUED)
    background = models.BooleanField(default=False, help_text=_("Run by the background worker."))
    options = models.JSONField(default=dict, blank=True)
    # Only the recognised columns, and only until the worker has run (then cleared).
    rows = models.JSONField(null=True, blank=True)
    report = models.JSONField(null=True, blank=True)
    error_code = models.CharField(max_length=50, blank=True)
    error = models.TextField(blank=True)
    created_count = models.PositiveIntegerField(default=0)
    skipped_count = models.PositiveIntegerField(default=0)
    error_count = models.PositiveIntegerField(default=0)
    audit_context = models.JSONField(default=dict, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    images_finished_at = models.DateTimeField(null=True, blank=True)

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Product Import")
        verbose_name_plural = _("Product Imports")
        indexes = [models.Index(fields=["organization", "-created_at"], name="product_import_org_idx")]

    def __str__(self):
        return f"{self.file_name or 'Import'} ({self.status})"


class ProductImportImageStatus(models.TextChoices):
    PENDING = "pending", _("Pending")
    PROCESSING = "processing", _("Processing")
    DONE = "done", _("Done")
    FAILED = "failed", _("Failed")


class ProductImportImage(TimeBasedModel):
    """One photo link from an import, waiting to be fetched and attached to its product."""

    job = auto_prefetch.ForeignKey(ProductImport, on_delete=models.CASCADE, related_name="images")
    product = auto_prefetch.ForeignKey("products.Product", on_delete=models.CASCADE, related_name="+")
    row = models.PositiveIntegerField()
    position = models.PositiveSmallIntegerField(default=0)
    url = models.URLField(max_length=2000)
    status = models.CharField(
        max_length=20, choices=ProductImportImageStatus, default=ProductImportImageStatus.PENDING
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=500, blank=True)
    product_image = auto_prefetch.ForeignKey(
        "products.ProductImage", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Product Import Image")
        verbose_name_plural = _("Product Import Images")
        ordering = ["row", "position"]
        indexes = [models.Index(fields=["job", "status", "next_attempt_at"], name="import_image_queue_idx")]
