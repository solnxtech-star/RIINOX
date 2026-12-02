from django import forms
from django.contrib import admin
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin
from unfold.decorators import display

from core.applications.products.models import Brand
from core.applications.products.models import Category
from core.applications.products.models import Product
from core.applications.products.models import ProductImage
from core.applications.products.models import StarterCatalogRecord
from core.helper.enums import UsersRole


@admin.register(Category)
class CategoryAdmin(ModelAdmin):
    list_display = ("id", "name", "organization", "is_active", "product_count")
    list_filter = ("organization", "is_active")
    search_fields = ("name", "description")
    list_select_related = ("organization",)

    @admin.display(description="Products")
    def product_count(self, obj):
        return obj.products.count()


@admin.register(StarterCatalogRecord)
class StarterCatalogRecordAdmin(ModelAdmin):
    """Read-only. Deleting a record lets the next seed run give that starter set again."""

    list_display = ("organization", "business_type", "categories_added", "brands_added", "created_at")
    list_filter = ("business_type",)
    search_fields = ("organization__name",)
    list_select_related = ("organization", "business_type")
    readonly_fields = ("organization", "business_type", "categories_added", "brands_added", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Brand)
class BrandAdmin(ModelAdmin):
    list_display = ("id", "name", "organization", "is_active", "product_count")
    list_filter = ("organization", "is_active")
    search_fields = ("name",)
    list_select_related = ("organization",)

    @admin.display(description="Products")
    def product_count(self, obj):
        return obj.products.count()

class ProductImageInline(admin.StackedInline):
    model = ProductImage
    extra = 1
    fields = ("image", "is_primary", "sort_order")

from core.applications.products.models import ProductBatch, ProductUnitConversion, ProductBulkDiscount

class ProductBatchInline(admin.StackedInline):
    model = ProductBatch
    extra = 1
    fields = ("batch_number", "expiry_date", "cost_price", "selling_price")

class ProductUnitConversionInline(admin.TabularInline):
    model = ProductUnitConversion
    extra = 1
    fields = ("unit_name", "multiplier", "price_override")

class ProductBulkDiscountInline(admin.TabularInline):
    model = ProductBulkDiscount
    extra = 1
    fields = ("min_quantity", "discount_amount")


class ProductAdminForm(forms.ModelForm):
    class Meta:
        model = Product
        fields = "__all__"

    def clean(self):
        cleaned_data = super().clean()
        org = cleaned_data.get("organization")
        category = cleaned_data.get("category")
        brand = cleaned_data.get("brand")

        if org:
            if category and getattr(category, "organization_id", None) != org.id:
                self.add_error("category", _("Selected category belongs to a different organization."))
            if brand and getattr(brand, "organization_id", None) != org.id:
                self.add_error("brand", _("Selected brand belongs to a different organization."))
        return cleaned_data


@admin.register(Product)
class ProductAdmin(ModelAdmin):
    form = ProductAdminForm
    list_filter = ("status", "category", "brand", "organization", "unit_of_measurement")
    search_fields = ("name", "sku", "barcode")
    list_select_related = ("category", "brand", "organization", "created_by")
    autocomplete_fields = ("category", "brand", "organization", "created_by")
    inlines = [ProductImageInline, ProductBatchInline, ProductUnitConversionInline, ProductBulkDiscountInline]

    fieldsets_common = (
        (None, {"fields": ("organization", "name", "sku", "barcode", "category", "brand", "status_badge")}),
        ("Description", {"fields": ("description", "quality_grade", "unit_of_measurement")}),
        ("Customer-facing price", {"fields": ("customer_sale_price",)}),
        ("Stock", {"fields": ("minimum_stock_level", "opening_stock", "current_stock")}),
    )
    fieldsets_admin_only = (
        ("Admin-only pricing", {"fields": ("purchase_cost", "vendor_sale_cost")}),
        ("Ownership", {"fields": ("created_by", "created_at", "updated_at")}),
    )

    @staticmethod
    def _is_privileged(user):
        return user.is_superuser or getattr(user, "role", None) in (UsersRole.OWNER, UsersRole.ADMIN)

    def get_fieldsets(self, request, obj=None):
        if self._is_privileged(request.user):
            return self.fieldsets_common + self.fieldsets_admin_only
        return self.fieldsets_common

    def get_list_display(self, request):
        base = ("id", "name", "sku", "category", "brand", "customer_sale_price", "current_stock", "status_badge")
        if self._is_privileged(request.user):
            return base + ("purchase_cost", "vendor_sale_cost")
        return base

    def get_readonly_fields(self, request, obj=None):
        readonly = ["current_stock", "created_at", "updated_at", "status_badge"]
        # opening_stock is a one-time figure recorded at creation — once the
        # product exists, treat it the same as current_stock: history, not
        # something to quietly retype later.
        if obj is not None:
            readonly.append("opening_stock")
        return readonly

    @display(description="Status", label=True)
    def status_badge(self, obj):
        colors = {
            "active": "success",
            "inactive": "warning",
            "discontinued": "danger",
            "archived": "info",
        }
        return obj.status, colors.get(obj.status, "info")


# ---------------------------------------------------------------------------
# Product photos and imports (read-only: they are created by the app, not by hand)
# ---------------------------------------------------------------------------
from core.applications.products.models import ProductImport  # noqa: E402
from core.applications.products.models import ProductImportImage  # noqa: E402


class _ReadOnlyAdmin(ModelAdmin):
    show_full_result_count = False  # no COUNT(*) over a big table on every page

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(ProductImage)
class ProductImageAdmin(_ReadOnlyAdmin):
    list_display = ["id", "product", "organization", "is_primary", "image_size", "created_at"]
    list_filter = ["is_primary", "created_at"]
    search_fields = ["product__name", "product__sku", "product__organization__name"]
    list_select_related = ["product__organization"]
    ordering = ["-created_at"]

    @display(description=_("Organization"))
    def organization(self, obj):
        return obj.product.organization

    def has_delete_permission(self, request, obj=None):
        return True  # removing a bad photo by hand is fine (storage is released)


class ProductImportImageInline(admin.TabularInline):
    model = ProductImportImage
    fields = ["row", "product", "status", "attempts", "error", "url"]
    readonly_fields = fields
    extra = 0
    can_delete = False
    show_change_link = False
    max_num = 0
    ordering = ["status", "row"]


@admin.register(ProductImport)
class ProductImportAdmin(_ReadOnlyAdmin):
    list_display = ["id", "organization", "file_name", "status", "background", "created_count",
                    "skipped_count", "error_count", "created_by", "created_at", "images_finished_at"]
    list_filter = ["status", "background", "created_at"]
    search_fields = ["id", "file_name", "organization__name"]
    list_select_related = ["organization", "created_by"]
    ordering = ["-created_at"]
    exclude = ["rows"]  # raw spreadsheet data: not useful here
    inlines = [ProductImportImageInline]


@admin.register(ProductImportImage)
class ProductImportImageAdmin(_ReadOnlyAdmin):
    list_display = ["row", "product", "status", "attempts", "error", "job", "updated_at"]
    list_filter = ["status"]
    search_fields = ["job__id", "product__name", "error"]
    list_select_related = ["product", "job"]
    ordering = ["job", "row", "position"]
