import uuid
from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from core.applications.products.models import (
    AttributeOption,
    ProductAttribute,
    Brand,
    Category,
    Product,
    ProductBatch,
    ProductBulkDiscount,
    ProductImage,
    ProductUnitConversion,
    ProductVariant,
)
from core.applications.products.services import (
    ProductRelationsInput,
    create_product,
    update_product,
)
from core.applications.products.stock import OpeningRow
from core.applications.products.units import check_unit_choice
from core.applications.users.services import has_org_permission
from core.applications.vendors.models import Vendor
from core.applications.warehouse.models import StockLocation, Warehouse
from core.helper.enums import PermissionCode


class ProductSupplierSerializer(serializers.Serializer):
    """Schema only: one supplier of the product."""

    id = serializers.CharField()
    company_name = serializers.CharField()
    is_primary = serializers.BooleanField()


class ProductSupplierAndArchiveFieldsMixin(serializers.Serializer):
    """
    Read fields shared by the product read and write serializers: the product's
    suppliers (main one first) and who archived it, when and why.
    """

    suppliers = serializers.SerializerMethodField(
        help_text="Every supplier of the product, the main one first (`is_primary`).",
    )
    archived_by_name = serializers.SerializerMethodField(
        help_text="Name of who archived the product. null when not archived.",
    )

    @extend_schema_field(ProductSupplierSerializer(many=True))
    def get_suppliers(self, obj):
        vendors = sorted(obj.vendors.all(), key=lambda v: (v.pk != obj.primary_supplier_id, v.company_name.lower()))
        return [
            {"id": str(v.pk), "company_name": v.company_name, "is_primary": v.pk == obj.primary_supplier_id}
            for v in vendors
        ]

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_archived_by_name(self, obj):
        user = obj.archived_by
        if user is None:
            return None
        return user.name or user.email.split("@")[0]


SUPPLIER_AND_ARCHIVE_FIELDS = [
    'primary_supplier', 'suppliers', 'archived_at', 'archived_by', 'archived_by_name', 'archive_reason',
]
SUPPLIER_AND_ARCHIVE_READ_ONLY = ['archived_at', 'archived_by', 'archive_reason']


class ProductBatchSerializer(serializers.ModelSerializer):
    """
    Serializer for product batches.
    Validates non-negative costs/prices and masks cost_price for users without VIEW_PRODUCT_COSTS.
    """
    class Meta:
        model = ProductBatch
        fields = ['id', 'batch_number', 'expiry_date', 'cost_price', 'selling_price']

    def validate(self, attrs):
        attrs = super().validate(attrs)
        cost = attrs.get('cost_price')
        if cost is not None and cost < 0:
            raise serializers.ValidationError({'cost_price': 'Cost price cannot be negative.'})
        selling = attrs.get('selling_price')
        if selling is not None and selling < 0:
            raise serializers.ValidationError({'selling_price': 'Selling price cannot be negative.'})
        return attrs

    def to_representation(self, instance):
        """
        Security: Mask purchasing cost if the requesting user lacks VIEW_PRODUCT_COSTS permission.
        """
        data = super().to_representation(instance)
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        org = None
        if hasattr(instance, 'product') and instance.product:
            org = instance.product.organization
        if org and user and user.is_authenticated:
            if not has_org_permission(user, org, PermissionCode.VIEW_PRODUCT_COSTS):
                data.pop('cost_price', None)
        return data


def _apply_variant_options(variant, options, apply_options) -> None:
    try:
        apply_options(variant, options)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(exc.message_dict) from exc


class ProductVariantSerializer(serializers.ModelSerializer):
    """
    Serializer for product variants (PRD §13/§14).
    Validates non-negative costs/prices and masks purchase_cost for users without VIEW_PRODUCT_COSTS.
    """
    option_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, write_only=True,
        help_text="Attribute options this variant is (one per attribute), from GET /attributes/. "
                  "Replaces the variant's options when sent. With options and no `name`, the name is built "
                  "from them, e.g. 'Red / L'.",
    )
    options = serializers.SerializerMethodField(help_text="The variant's options, in attribute order.")

    class Meta:
        model = ProductVariant
        fields = ['id', 'name', 'sku', 'barcode', 'purchase_cost', 'customer_sale_price', 'is_active',
                  'option_ids', 'options']
        read_only_fields = ['id']
        extra_kwargs = {'name': {'required': False, 'allow_blank': True}}  # noqa: RUF012

    @extend_schema_field(serializers.ListField(child=serializers.DictField()))
    def get_options(self, obj) -> list:
        if not getattr(obj, "pk", None):
            return []
        options = sorted(obj.options.all(), key=lambda o: (o.attribute.sort_order, o.attribute.name))
        return [
            {"id": str(o.pk), "attribute_id": str(o.attribute_id), "attribute": o.attribute.name, "value": o.value}
            for o in options
        ]

    def validate(self, attrs):
        attrs = super().validate(attrs)
        from core.applications.products.attributes import name_from_options
        from core.applications.products.attributes import resolve_options

        if "option_ids" in attrs:
            view = self.context.get("view")
            organization = getattr(view, "organization", None)
            try:
                attrs["options"] = resolve_options(organization, attrs.pop("option_ids"))
            except DjangoValidationError as exc:
                raise serializers.ValidationError(exc.message_dict) from exc
            if not (attrs.get("name") or "").strip() and attrs["options"]:
                attrs["name"] = name_from_options(attrs["options"])
        if not self.instance and not (attrs.get("name") or "").strip():
            raise serializers.ValidationError({"name": "Give the variant a name, or pick its options."})
        cost = attrs.get('purchase_cost')
        if cost is not None and cost < 0:
            raise serializers.ValidationError({'purchase_cost': 'Purchase cost cannot be negative.'})
        price = attrs.get('customer_sale_price')
        if price is not None and price < 0:
            raise serializers.ValidationError({'customer_sale_price': 'Customer sale price cannot be negative.'})
        return attrs

    def create(self, validated_data):
        from core.applications.products.attributes import apply_options

        options = validated_data.pop("options", None)
        variant = super().create(validated_data)
        _apply_variant_options(variant, options, apply_options)
        return variant

    def update(self, instance, validated_data):
        from core.applications.products.attributes import apply_options

        options = validated_data.pop("options", None)
        variant = super().update(instance, validated_data)
        _apply_variant_options(variant, options, apply_options)
        return variant

    def to_representation(self, instance):
        """
        Security: Mask purchasing cost if the requesting user lacks VIEW_PRODUCT_COSTS permission.
        """
        data = super().to_representation(instance)
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        org = None
        if hasattr(instance, 'product') and instance.product:
            org = instance.product.organization
        if org and user and user.is_authenticated:
            if not has_org_permission(user, org, PermissionCode.VIEW_PRODUCT_COSTS):
                data.pop('purchase_cost', None)
        return data


class ProductBulkDiscountSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductBulkDiscount
        fields = ['id', 'unit_name', 'min_quantity', 'discount_type', 'discount_amount']
        extra_kwargs = {  # noqa: RUF012
            'unit_name': {
                'required': False, 'allow_null': True,
                'help_text': "The unit the quantity is counted in: the product's base unit or one of its "
                             "unit_conversions (e.g. 'carton'). Leave out for the base unit.",
            },
            'min_quantity': {
                'min_value': 1,
                'help_text': "Buy this many or more (in `unit_name`) for the discount to apply.",
            },
            'discount_type': {
                'required': False,
                'help_text': "`per_unit` (default): NGN off each unit. `line_total`: NGN off the line once. "
                             "`percent`: % off the line value (0-100).",
            },
            'discount_amount': {
                'help_text': "NGN amount for per_unit / line_total, or the percentage for percent.",
            },
        }

    def validate_discount_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError('The discount must be more than 0.')
        return value


class ProductUnitConversionSerializer(serializers.ModelSerializer):
    effective_price = serializers.DecimalField(
        max_digits=12, decimal_places=2, read_only=True, allow_null=True,
        help_text="What ONE of this unit sells for: `price_override` if set, else the product's selling "
                  "price x `multiplier`. Show it as the unit's price; send `price_override` only to change it.",
    )
    price_is_custom = serializers.SerializerMethodField(
        help_text="True when `price_override` is set (a custom price), false when it's calculated.",
    )

    class Meta:
        model = ProductUnitConversion
        fields = ['id', 'unit_name', 'display_name', 'multiplier', 'price_override', 'effective_price',
                  'price_is_custom']
        extra_kwargs = {  # noqa: RUF012
            'display_name': {
                'required': False, 'allow_blank': True,
                'help_text': "Optional: the business's own name for this unit, shown on the product, cart, "
                             "receipt and invoice instead of the standard label (unit `tray` shown as "
                             "\"Display tray (12 sachets)\"). Up to 60 characters. `unit_name` still comes "
                             "from GET /api/units/.",
            },
            'multiplier': {
                'required': False, 'allow_null': True,
                'help_text': "How many base units one of this unit holds (carton of 12 -> 12). Filled in "
                             "automatically for fixed units (1 l = 1000 ml, 1 kg = 1000 g, 1 dozen = 12 pcs, 1 yd = 3 ft). "
                             "Must be at least 1: the base unit is the smallest unit you sell. See GET /api/units/.",
            },
        }

    def get_price_is_custom(self, obj) -> bool:
        return getattr(obj, "price_override", None) is not None

    def validate_display_name(self, value):
        return " ".join((value or "").split())  # trim and collapse spaces

    def validate_multiplier(self, value):
        if value is not None and value <= 0:
            raise serializers.ValidationError('Multiplier must be greater than zero.')
        return value


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name", "description", "is_active", "organization", "created_at", "updated_at"]
        read_only_fields = ["id", "organization", "created_at", "updated_at"]

    def validate_name(self, value):
        view = self.context.get("view")
        org = getattr(view, "organization", None)
        if org:
            name_val = value.strip()
            qs = Category.objects.filter(organization=org, name__iexact=name_val)
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError("A category with this name already exists in your organization.")
        return value.strip()

    def validate(self, attrs):
        attrs = super().validate(attrs)
        view = self.context.get("view")
        url_org = getattr(view, "organization", None) if view else None
        if url_org and hasattr(self, "initial_data") and isinstance(self.initial_data, dict):
            raw_org = self.initial_data.get("organization")
            if raw_org:
                try:
                    if uuid.UUID(str(raw_org)) != uuid.UUID(str(url_org.id)):
                        raise serializers.ValidationError({"organization": "Organization does not match URL path."})
                except (ValueError, AttributeError):
                    raise serializers.ValidationError({"organization": "Invalid organization UUID."})
        return attrs


class BrandSerializer(serializers.ModelSerializer):
    class Meta:
        model = Brand
        fields = ["id", "name", "is_active", "organization", "created_at", "updated_at"]
        read_only_fields = ["id", "organization", "created_at", "updated_at"]

    def validate_name(self, value):
        view = self.context.get("view")
        org = getattr(view, "organization", None)
        if org:
            name_val = value.strip()
            qs = Brand.objects.filter(organization=org, name__iexact=name_val)
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError("A brand with this name already exists in your organization.")
        return value.strip()

    def validate(self, attrs):
        attrs = super().validate(attrs)
        view = self.context.get("view")
        url_org = getattr(view, "organization", None) if view else None
        if url_org and hasattr(self, "initial_data") and isinstance(self.initial_data, dict):
            raw_org = self.initial_data.get("organization")
            if raw_org:
                try:
                    if uuid.UUID(str(raw_org)) != uuid.UUID(str(url_org.id)):
                        raise serializers.ValidationError({"organization": "Organization does not match URL path."})
                except (ValueError, AttributeError):
                    raise serializers.ValidationError({"organization": "Invalid organization UUID."})
        return attrs


MAX_IMAGE_BYTES = 5 * 1024 * 1024
ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP"}


class ProductImageSerializer(serializers.ModelSerializer):
    """
    A product photo. Upload with multipart/form-data (`image` file); the response's
    `image` is the full URL. JPEG, PNG or WebP, at most 5 MB.
    """

    image = serializers.ImageField(
        help_text="On upload: the file (multipart/form-data). In responses: the image URL. JPEG/PNG/WebP, max 5 MB."
    )
    is_primary = serializers.BooleanField(
        required=False, default=False,
        help_text="The main photo shown in lists. The first image is always main; setting true demotes the old one.",
    )
    sort_order = serializers.IntegerField(
        required=False, min_value=0, help_text="Display order, lowest first. Defaults to after the last image."
    )

    class Meta:
        model = ProductImage
        fields = ["id", "image", "is_primary", "sort_order", "created_at"]
        read_only_fields = ["id", "created_at"]

    def validate_image(self, value):
        if value.size > MAX_IMAGE_BYTES:
            raise serializers.ValidationError("Images can be at most 5 MB.")
        image_format = getattr(getattr(value, "image", None), "format", None)
        if image_format not in ALLOWED_IMAGE_FORMATS:
            raise serializers.ValidationError("Upload a JPEG, PNG or WebP image.")
        return value


class ProductImageUpdateSerializer(serializers.Serializer):
    """PATCH body: make an image main and/or reorder it. The file itself can't be replaced: upload a new one."""

    is_primary = serializers.BooleanField(required=False)
    sort_order = serializers.IntegerField(required=False, min_value=0)


class ProductImagesFieldsMixin(serializers.Serializer):
    """`images` (ordered) and `primary_image_url`, read from the prefetched images (no extra queries)."""

    images = serializers.SerializerMethodField(help_text="Product photos, in display order.")
    primary_image_url = serializers.SerializerMethodField(
        help_text="URL of the main photo, or null. Use it for thumbnails in lists."
    )

    def _images(self, obj):
        return sorted(obj.images.all(), key=lambda image: (image.sort_order, -image.created_at.timestamp()))

    @extend_schema_field(ProductImageSerializer(many=True))
    def get_images(self, obj):
        return ProductImageSerializer(self._images(obj), many=True, context=self.context).data

    @extend_schema_field(OpenApiTypes.URI)
    def get_primary_image_url(self, obj) -> str | None:
        images = self._images(obj)
        primary = next((image for image in images if image.is_primary), images[0] if images else None)
        if primary is None or not primary.image:
            return None
        url = primary.image.url
        request = self.context.get("request")
        return request.build_absolute_uri(url) if request is not None and url.startswith("/") else url


class ProductUnitFieldsMixin:
    """Refuses retired units ("Other") on products, unless the product already has it saved."""

    def _check_unit(self, value, field):
        current = getattr(self.instance, field, None) if getattr(self, 'instance', None) else None
        try:
            check_unit_choice(value, current)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages) from None
        return value

    def validate_unit_of_measurement(self, value):
        return self._check_unit(value, 'unit_of_measurement')

    def validate_low_stock_alert_unit(self, value):
        return self._check_unit(value, 'low_stock_alert_unit')


class ProductSerializer(ProductUnitFieldsMixin, ProductImagesFieldsMixin, ProductSupplierAndArchiveFieldsMixin,
                        serializers.ModelSerializer):
    batches = ProductBatchSerializer(many=True, read_only=True)
    bulk_discounts = ProductBulkDiscountSerializer(many=True, read_only=True)
    unit_conversions = ProductUnitConversionSerializer(many=True, read_only=True)
    variants = ProductVariantSerializer(many=True, read_only=True)
    current_stock = serializers.SerializerMethodField(
        help_text=(
            "On-hand stock summed over the caller's locations, or at one location when the "
            "request has `?location=`. Products are organization-wide; stock is per location."
        ),
    )

    class Meta:
        model = Product
        fields = [
            'id', 'visible', 'created_at', 'updated_at', 'name', 'sku', 'barcode',
            'description', 'quality_grade', 'unit_of_measurement', 'product_type',
            'tax_config', 'tax_rate', 'tax_category', 'track_inventory', 'track_batches',
            'purchase_cost', 'vendor_sale_cost', 'customer_sale_price',
            'minimum_stock_level', 'low_stock_alert_unit', 'opening_stock',
            'status', 'organization', 'category', 'brand', 'created_by',
            'current_stock', 'batches', 'bulk_discounts', 'unit_conversions', 'variants',
            'images', 'primary_image_url', *SUPPLIER_AND_ARCHIVE_FIELDS,
        ]
        read_only_fields = ['id', 'visible', 'opening_stock', 'status', 'organization', 'created_by',
                            'created_at', 'updated_at', 'primary_supplier', *SUPPLIER_AND_ARCHIVE_READ_ONLY]

    @extend_schema_field(OpenApiTypes.INT)
    def get_current_stock(self, obj) -> int:
        # Lists and details annotate `stock_on_hand` (scoped, one query per page).
        # Fallback for objects that weren't loaded through the viewset.
        annotated = getattr(obj, "stock_on_hand", None)
        return annotated if annotated is not None else obj.current_stock

    def validate(self, attrs):
        attrs = super().validate(attrs)
        view = self.context.get('view')
        url_org = getattr(view, 'organization', None) if view else None
        org = url_org or (self.instance.organization if self.instance else None)
        if org:
            category = attrs.get('category')
            if category and getattr(category, 'organization_id', None) != org.id:
                raise serializers.ValidationError(
                    {'category': 'Selected category belongs to a different organization.'}
                )

            brand = attrs.get('brand')
            if brand and getattr(brand, 'organization_id', None) != org.id:
                raise serializers.ValidationError(
                    {'brand': 'Selected brand belongs to a different organization.'}
                )

            tax_category = attrs.get('tax_category')
            if tax_category and tax_category.organization_id != org.id:
                raise serializers.ValidationError(
                    {'tax_category': 'Selected tax category belongs to a different organization.'}
                )
        return attrs

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        if request is not None and hasattr(request, 'query_params'):
            warehouse_filter = request.query_params.get('warehouse')
            if warehouse_filter:
                try:
                    target_warehouse_uuid = uuid.UUID(str(warehouse_filter))
                    data['current_stock'] = sum(
                        inventory_record.quantity
                        for inventory_record in instance.inventory_records.all()
                        if uuid.UUID(str(inventory_record.warehouse_id)) == target_warehouse_uuid
                    )
                except (ValueError, TypeError):
                    pass

        user = getattr(request, 'user', None)
        if instance.organization and user and user.is_authenticated:
            if not has_org_permission(user, instance.organization, PermissionCode.VIEW_PRODUCT_COSTS):
                data.pop('purchase_cost', None)
                data.pop('vendor_sale_cost', None)
        return data


class OpeningStockRowSerializer(serializers.Serializer):
    """One opening stock row: a branch and quantity, optionally for a variant, batch and storage area."""

    warehouse_id = serializers.PrimaryKeyRelatedField(
        queryset=Warehouse.objects.all(), help_text="The branch holding this stock.",
    )
    quantity = serializers.IntegerField(min_value=1)
    variant_sku = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=100,
        help_text="SKU of one of the `variants` sent in the same request. Required when the product has variants.",
    )
    batch_number = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=100,
        help_text="The batch: one from `batches` in the same request, or a new one created here. "
                  "Required when track_batches is true.",
    )
    expiry_date = serializers.DateField(required=False, allow_null=True, help_text="For a new batch.")
    location_id = serializers.PrimaryKeyRelatedField(
        queryset=StockLocation.objects.all(), required=False, allow_null=True,
        help_text="Storage area (shelf/bin) in that branch.",
    )


class _StockRefSerializer(serializers.Serializer):
    id = serializers.CharField(read_only=True)
    name = serializers.CharField(read_only=True)


class _StockBatchSerializer(serializers.Serializer):
    id = serializers.CharField(read_only=True)
    batch_number = serializers.CharField(read_only=True)
    expiry_date = serializers.DateField(read_only=True, allow_null=True)


class _StockVariantSerializer(serializers.Serializer):
    id = serializers.CharField(read_only=True)
    name = serializers.CharField(read_only=True)
    sku = serializers.CharField(read_only=True, allow_null=True)


class StockRowSerializer(serializers.Serializer):
    """Stock held for one product at one branch, for one variant and batch, in one storage area."""

    inventory_id = serializers.CharField(source="pk", read_only=True)
    branch = _StockRefSerializer(source="warehouse", read_only=True)
    variant = _StockVariantSerializer(read_only=True, allow_null=True)
    batch = _StockBatchSerializer(read_only=True, allow_null=True)
    location = _StockRefSerializer(read_only=True, allow_null=True, help_text="Storage area, or null when not placed.")
    quantity = serializers.IntegerField(read_only=True)


class ProductStockSerializer(serializers.Serializer):
    """Response of GET products/{id}/stock/."""

    product_id = serializers.CharField(read_only=True)
    total = serializers.IntegerField(read_only=True, help_text="Sum of the rows returned.")
    rows = StockRowSerializer(many=True, read_only=True)


class StockPlaceSerializer(serializers.Serializer):
    inventory_id = serializers.UUIDField(help_text="`inventory_id` of a row from GET products/{id}/stock/.")
    location_id = serializers.PrimaryKeyRelatedField(
        queryset=StockLocation.objects.select_related("warehouse"), allow_null=True,
        help_text="Storage area in the row's branch, or null to take the stock out of its storage area.",
    )


class BatchCorrectionSerializer(serializers.Serializer):
    batch_number = serializers.CharField(required=False, max_length=100)
    expiry_date = serializers.DateField(required=False, allow_null=True)

    def validate(self, attrs):
        unknown = sorted(set(self.initial_data) - set(self.fields))
        if unknown:
            raise serializers.ValidationError(
                {key: ["Only batch_number and expiry_date can be corrected."] for key in unknown})
        if not attrs:
            raise serializers.ValidationError("Send batch_number and/or expiry_date.")
        return attrs


class ProductCreateSerializer(ProductUnitFieldsMixin, ProductImagesFieldsMixin, ProductSupplierAndArchiveFieldsMixin,
                              serializers.ModelSerializer):
    opening_stock_rows = OpeningStockRowSerializer(
        many=True, write_only=True, required=False,
        help_text="Opening stock per branch, variant, batch and storage area (create only). Use instead of "
                  "quantity_in_stock + warehouse_id. The saved rows come back in `stock_rows`.",
    )
    stock_rows = serializers.SerializerMethodField(help_text="The product's stock, row by row (see GET .../stock/).")
    supplier_ids = serializers.PrimaryKeyRelatedField(
        queryset=Vendor.objects.all(),
        many=True,
        write_only=True,
        required=False,
        help_text=(
            "The product's other suppliers (vendor ids), not counting `primary_supplier`. Replaces the "
            "list when sent; leave out to keep it. Send [] to clear it. Read them back from `suppliers`."
        ),
    )
    quantity_in_stock = serializers.IntegerField(write_only=True, required=False, default=0, help_text="Initial opening stock quantity")
    warehouse_id = serializers.PrimaryKeyRelatedField(
        queryset=Warehouse.objects.all(),
        write_only=True,
        required=False,
        help_text="Warehouse ID for opening stock"
    )

    batches = ProductBatchSerializer(many=True, required=False)
    bulk_discounts = ProductBulkDiscountSerializer(many=True, required=False)
    unit_conversions = ProductUnitConversionSerializer(many=True, required=False)
    variants = ProductVariantSerializer(many=True, required=False)

    class Meta:
        model = Product
        fields = [
            'id', 'visible', 'created_at', 'updated_at', 'name', 'sku', 'barcode',
            'description', 'quality_grade', 'unit_of_measurement', 'product_type',
            'tax_config', 'tax_rate', 'tax_category', 'track_inventory', 'track_batches',
            'purchase_cost', 'vendor_sale_cost', 'customer_sale_price',
            'minimum_stock_level', 'low_stock_alert_unit', 'opening_stock',
            'status', 'organization', 'category', 'brand', 'created_by',
            'quantity_in_stock', 'warehouse_id', 'batches', 'bulk_discounts', 'unit_conversions', 'variants',
            'images', 'primary_image_url', 'supplier_ids', 'opening_stock_rows', 'stock_rows',
            *SUPPLIER_AND_ARCHIVE_FIELDS,
        ]
        # opening_stock is filled from quantity_in_stock; visible is an internal flag.
        read_only_fields = ['id', 'visible', 'opening_stock', 'status', 'organization', 'created_by',
                            'created_at', 'updated_at', *SUPPLIER_AND_ARCHIVE_READ_ONLY]
        extra_kwargs = {  # noqa: RUF012
            'primary_supplier': {
                'required': False, 'allow_null': True,
                'help_text': "Vendor id of the main supplier, or null for none. It is also listed in "
                             "`suppliers` with is_primary true.",
            },
            'sku': {
                'required': False, 'allow_blank': True, 'allow_null': True,
                'help_text': "Unique in the organization. Leave out or blank to have one generated from the "
                             "name, e.g. 'CC5-7K2Q9M'. Can't be emptied once set. Services, digital and "
                             "non-stock items have no SKU (null) and no barcode: sending one is a 400.",
            },
            # The model defaults the price to 0, so a form that forgot the field used to save a
            # product that sells for free. Required on create, and never 0 or less.
            'customer_sale_price': {
                'required': True,
                'min_value': Decimal('0.01'),
                'error_messages': {
                    'required': 'Set a selling price.',
                    'min_value': 'The selling price must be more than 0.',
                },
                'help_text': 'Price of ONE base unit (e.g. one bottle). Required; must be more than 0.',
            },
        }

    def validate(self, attrs):
        attrs = super().validate(attrs)
        request = self.context.get('request')
        view = self.context.get('view')
        user = getattr(request, 'user', None)
        url_org = getattr(view, 'organization', None) if view else None

        if url_org and hasattr(self, 'initial_data') and isinstance(self.initial_data, dict):
            raw_org = self.initial_data.get('organization')
            if raw_org:
                try:
                    if uuid.UUID(str(raw_org)) != uuid.UUID(str(url_org.id)):
                        raise serializers.ValidationError({'organization': 'Organization does not match URL path.'})
                except (ValueError, AttributeError):
                    raise serializers.ValidationError({'organization': 'Invalid organization UUID.'})

        org = url_org or (self.instance.organization if self.instance else None)

        if org:
            category = attrs.get('category')
            if category and getattr(category, 'organization_id', None) != org.id:
                raise serializers.ValidationError(
                    {'category': 'Selected category belongs to a different organization.'}
                )

            brand = attrs.get('brand')
            if brand and getattr(brand, 'organization_id', None) != org.id:
                raise serializers.ValidationError(
                    {'brand': 'Selected brand belongs to a different organization.'}
                )

            tax_category = attrs.get('tax_category')
            if tax_category and tax_category.organization_id != org.id:
                raise serializers.ValidationError(
                    {'tax_category': 'Selected tax category belongs to a different organization.'}
                )

            primary = attrs.get('primary_supplier')
            if primary and primary.organization_id != org.id:
                raise serializers.ValidationError(
                    {'primary_supplier': 'Selected supplier belongs to a different organization.'}
                )
            if any(vendor.organization_id != org.id for vendor in attrs.get('supplier_ids') or []):
                raise serializers.ValidationError(
                    {'supplier_ids': 'A selected supplier belongs to a different organization.'}
                )

            warehouse = attrs.get('warehouse_id')
            if warehouse and getattr(warehouse, 'organization_id', None) != org.id:
                raise serializers.ValidationError(
                    {'warehouse_id': 'Selected warehouse belongs to a different organization.'}
                )
            for row in attrs.get('opening_stock_rows') or []:
                if row['warehouse_id'].organization_id != org.id:
                    raise serializers.ValidationError(
                        {'opening_stock_rows': 'A branch belongs to a different organization.'}
                    )

        # Enforce non-negative price/cost amounts
        for price_field in ('customer_sale_price', 'purchase_cost', 'vendor_sale_cost'):
            val = attrs.get(price_field)
            if val is not None and val < 0:
                raise serializers.ValidationError({price_field: 'Value cannot be negative.'})

        # Enforce warehouse when opening stock is specified (PRD §15)
        if attrs.get('quantity_in_stock', 0) > 0 and not attrs.get('warehouse_id'):
            raise serializers.ValidationError(
                {'warehouse_id': 'Warehouse is required when opening stock is specified.'}
            )

        if org and user and user.is_authenticated:
            cost_fields = {'purchase_cost', 'vendor_sale_cost'}
            if any(field in attrs for field in cost_fields):
                if not has_org_permission(user, org, PermissionCode.EDIT_PRODUCT_COSTS):
                    raise serializers.ValidationError(
                        {'purchase_cost': 'You do not have permission to edit product costs in this organization.'}
                    )

            if 'customer_sale_price' in attrs and self.instance:
                if self.instance.customer_sale_price != attrs['customer_sale_price']:
                    if not has_org_permission(user, org, PermissionCode.EDIT_SELLING_PRICE):
                        raise serializers.ValidationError(
                            {'customer_sale_price': 'You do not have permission to edit selling prices in this organization.'}
                        )

            # Enforce EDIT_PRODUCT_COSTS on nested batches
            batches = attrs.get('batches') or []
            if any(b.get('cost_price') is not None for b in batches):
                if not has_org_permission(user, org, PermissionCode.EDIT_PRODUCT_COSTS):
                    raise serializers.ValidationError(
                        {'batches': 'You do not have permission to set batch costs.'}
                    )

            # Enforce EDIT_PRODUCT_COSTS on nested variants
            variants = attrs.get('variants') or []
            if any(v.get('purchase_cost') is not None for v in variants):
                if not has_org_permission(user, org, PermissionCode.EDIT_PRODUCT_COSTS):
                    raise serializers.ValidationError(
                        {'variants': 'You do not have permission to set variant purchase costs.'}
                    )
        return attrs

    @extend_schema_field(StockRowSerializer(many=True))
    def get_stock_rows(self, obj):
        from core.applications.products.stock import stock_rows

        if not obj.pk:
            return []
        return StockRowSerializer(stock_rows(obj), many=True).data

    def create(self, validated_data):
        quantity_in_stock = validated_data.pop('quantity_in_stock', 0)
        warehouse = validated_data.pop('warehouse_id', None)
        opening_rows = [
            OpeningRow(
                warehouse=row['warehouse_id'], quantity=row['quantity'],
                variant_sku=(row.get('variant_sku') or '').strip(),
                batch_number=(row.get('batch_number') or '').strip(),
                expiry_date=row.get('expiry_date'), location=row.get('location_id'),
            )
            for row in validated_data.pop('opening_stock_rows', None) or []
        ]
        batches_data = validated_data.pop('batches', [])
        discounts_data = validated_data.pop('bulk_discounts', [])
        units_data = validated_data.pop('unit_conversions', [])
        variants_data = validated_data.pop('variants', [])

        view = self.context.get('view')
        organization = validated_data.pop('organization', None) or (getattr(view, 'organization', None) if view else None)
        created_by = validated_data.pop('created_by', None)
        if created_by is None and 'request' in self.context:
            created_by = self.context['request'].user

        return create_product(
            organization=organization,
            created_by=created_by,
            quantity_in_stock=quantity_in_stock,
            warehouse=warehouse,
            batches=batches_data,
            bulk_discounts=discounts_data,
            unit_conversions=units_data,
            variants=variants_data,
            opening_rows=opening_rows,
            **validated_data,
        )

    def update(self, instance, validated_data):
        # Discard opening stock fields as they are only relevant on creation
        validated_data.pop('quantity_in_stock', None)
        validated_data.pop('warehouse_id', None)
        validated_data.pop('opening_stock_rows', None)

        batches_data = validated_data.pop('batches', None)
        discounts_data = validated_data.pop('bulk_discounts', None)
        units_data = validated_data.pop('unit_conversions', None)
        variants_data = validated_data.pop('variants', None)

        user = self.context['request'].user if 'request' in self.context else instance.created_by

        return update_product(
            product=instance,
            user=user,
            batches=batches_data,
            bulk_discounts=discounts_data,
            unit_conversions=units_data,
            variants=variants_data,
            **validated_data,
        )


class AttributeOptionSerializer(serializers.ModelSerializer):
    class Meta:
        model = AttributeOption
        fields = ["id", "value", "sort_order"]
        read_only_fields = ["id"]

    def validate_value(self, value):
        value = (value or "").strip()
        if not value:
            raise serializers.ValidationError("Enter a value.")
        return value


class ProductAttributeSerializer(serializers.ModelSerializer):
    options = AttributeOptionSerializer(many=True, read_only=True)
    option_values = serializers.ListField(
        child=serializers.CharField(max_length=60), required=False, write_only=True,
        help_text="On create: the options in order, e.g. ['S', 'M', 'L']. Add more later with POST .../options/.",
    )

    class Meta:
        model = ProductAttribute
        fields = ["id", "name", "sort_order", "options", "option_values"]
        read_only_fields = ["id"]

    def validate_name(self, value):
        value = (value or "").strip()
        if not value:
            raise serializers.ValidationError("Enter a name.")
        organization = getattr(self.context.get("view"), "organization", None)
        taken = ProductAttribute.objects.filter(organization=organization, name__iexact=value)
        if self.instance:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.exists():
            raise serializers.ValidationError(f"There's already an attribute called {value!r}.")
        return value

    def validate_option_values(self, values):
        cleaned = [v.strip() for v in values if v and v.strip()]
        lowered = [v.lower() for v in cleaned]
        if len(set(lowered)) != len(lowered):
            raise serializers.ValidationError("Each option must be different.")
        return cleaned

    def create(self, validated_data):
        values = validated_data.pop("option_values", [])
        attribute = ProductAttribute.objects.create(**validated_data)
        AttributeOption.objects.bulk_create(
            [AttributeOption(attribute=attribute, value=value, sort_order=index) for index, value in enumerate(values)]
        )
        return attribute

    def update(self, instance, validated_data):
        validated_data.pop("option_values", None)  # options are managed through their own endpoints
        return super().update(instance, validated_data)


class ProductImportSerializer(serializers.Serializer):
    """Upload for a product import. `dry_run` (the default) only checks; nothing is saved."""

    file = serializers.FileField(help_text="CSV (comma, semicolon or tab) or .xlsx; 2 MB and 500 rows at most.")
    dry_run = serializers.BooleanField(default=True, help_text="true: check only. false: import.")
    create_missing = serializers.BooleanField(
        default=True, help_text="Create categories and brands that don't exist yet."
    )
    skip_invalid = serializers.BooleanField(
        default=False, help_text="Import the good rows and leave rows with problems out."
    )
    location = serializers.UUIDField(
        required=False, allow_null=True, help_text="Branch for opening quantities. Needed if any row has one."
    )
    default_price = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=Decimal("0.01"), required=False, allow_null=True,
        help_text="Selling price for rows without one (or a file with no price column); each such row is "
        "flagged with a warning so it can be corrected later.",
    )


class ProductImportJobSerializer(serializers.ModelSerializer):
    """One import in the history list."""

    created_by_name = serializers.SerializerMethodField()
    images = serializers.SerializerMethodField()

    class Meta:
        from core.applications.products.models import ProductImport

        model = ProductImport
        fields = [
            "id", "file_name", "status", "background", "created_by", "created_by_name",
            "created_count", "skipped_count", "error_count", "error_code", "error",
            "created_at", "started_at", "finished_at", "images_finished_at", "images",
        ]
        read_only_fields = fields

    def get_created_by_name(self, obj) -> str | None:
        user = obj.created_by
        return (getattr(user, "name", "") or getattr(user, "email", "")) if user else None

    def get_images(self, obj) -> dict:
        return {
            "total": getattr(obj, "images_total", 0),
            "done": getattr(obj, "images_done", 0),
            "failed": getattr(obj, "images_failed", 0),
        }


class ProductImportJobDetailSerializer(ProductImportJobSerializer):
    """One import with its full report and photo progress."""

    class Meta(ProductImportJobSerializer.Meta):
        fields = [*ProductImportJobSerializer.Meta.fields, "options", "report"]
        read_only_fields = fields

    def get_images(self, obj) -> dict:
        from core.applications.products.import_images import progress

        return progress(obj)


class ImageSearchSerializer(serializers.Serializer):
    """POST .../products/search-by-image/: a photo of the product (multipart, field `image`)."""

    image = serializers.ImageField(help_text="A photo of the product. JPEG/PNG/WebP, max 5 MB.")
    limit = serializers.IntegerField(required=False, min_value=1, max_value=20, default=5)

    def validate_image(self, value):
        return ProductImageSerializer.validate_image(self, value)
