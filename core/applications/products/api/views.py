from rest_framework import viewsets, mixins, status
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter, OrderingFilter
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from drf_spectacular.utils import extend_schema_view
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from core.applications.products.units import unit_catalog
from rest_framework.permissions import IsAuthenticated
from django.db.models import F
from django.db.models import ProtectedError
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import ValidationError

from core.applications.products.models import AttributeOption, ProductAttribute
from core.applications.products.models import Brand, Category, Product, ProductImage, ProductVariant
from core.helper.custom_exceptions import BusinessRuleError
from core.applications.inventory.api.serializers import InventorySummarySerializer
from core.applications.inventory.services import get_inventory_summary
from core.applications.products.api.serializers import (
    ImageSearchSerializer,
    AttributeOptionSerializer,
    ProductAttributeSerializer,
    BrandSerializer,
    CategorySerializer,
    ProductSerializer,
    ProductCreateSerializer,
    ProductVariantSerializer,
    ProductImageSerializer,
    ProductImageUpdateSerializer,
)
from core.applications.products.api.schemas import brand_schema, category_schema, product_schema
from core.applications.products.api.schemas import product_image_schema
from core.applications.products.api.permissions import (
    AttributePermission,
    BrandPermission,
    CategoryPermission,
    ProductImagePermission,
    ProductPermission,
)
from core.applications.users.permissions import OrganizationScopedMixin
from core.applications.products.services import archive_product, restore_product
from core.applications.products.services import add_product_image
from core.applications.products.services import delete_product_image
from core.applications.products.services import update_product_image
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from core.applications.subscriptions.services.entitlements import ensure_subscription_active
from core.applications.subscriptions.services.usage import release_usage
from core.helper.enums import ProductStatusChoices, UsageMetric

from core.applications.notification.audit.services import record as audit_record
from core.applications.notification.audit.context import AuditContext
from core.applications.notification.audit.action import AuditAction
from core.applications.warehouse.access import parse_location_param

_TRUE = {"true", "1", "yes"}
_FALSE = {"false", "0", "no"}


def _flag(params, name: str) -> bool:
    """A strict boolean query flag: true/false/1/0/yes/no, absent = false, else 400."""
    raw = params.get(name)
    if raw is None or raw == "":
        return False
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ValidationError({name: ["Must be true or false."]})


@product_schema
class ProductViewSet(OrganizationScopedMixin, viewsets.ModelViewSet):
    """
    Tenant-scoped ViewSet for Products.
    Enforces URL-based organization boundaries, granular role permissions,
    and automatic fallback from deletion to soft-archiving when records exist.
    """
    permission_classes = [IsAuthenticated, ProductPermission]
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["name", "sku", "barcode"]
    ordering_fields = ["name", "customer_sale_price", "created_at", "updated_at"]
    ordering = ["name"]

    def get_queryset(self):
        """
        Returns products strictly scoped to the active organization extracted from URL path.
        Includes optimized prefetching of batches, discounts, conversions, and variants.
        """
        user = self.request.user
        if not user.is_authenticated:
            return Product.objects.none()

        if not self.organization:
            return Product.objects.none()

        # Eager load related entities to eliminate N+1 queries across nested representations
        qs = Product.objects.for_organization(self.organization).with_details()

        # Query param filters (PRD §13/§14/§47)
        status_param = self.request.query_params.get("status")
        if status_param:
            qs = qs.filter(status=status_param)
        category_param = self.request.query_params.get("category")
        if category_param:
            qs = qs.filter(category_id=category_param)
        brand_param = self.request.query_params.get("brand")
        if brand_param:
            qs = qs.filter(brand_id=brand_param)
        product_type = self.request.query_params.get("product_type")
        if product_type:
            qs = qs.filter(product_type=product_type)
        warehouse_param = self.request.query_params.get("warehouse")
        if warehouse_param:
            qs = qs.filter(inventory_records__warehouse_id=warehouse_param).distinct()

        # Stock per location (PRD §35): the catalogue is organization-wide, stock is
        # summed over the caller's locations, or one location with ?location=.
        params = self.request.query_params
        qs = qs.with_stock(self.location_scope, parse_location_param(params))
        if _flag(params, "in_stock"):
            qs = qs.filter(stock_on_hand__gt=0)
        if _flag(params, "low_stock"):
            qs = qs.filter(track_inventory=True, stock_on_hand__lte=F("minimum_stock_level"))

        return qs

    def get_serializer_class(self):
        if self.action == "summary":
            return InventorySummarySerializer
        if self.action in ['create', 'update', 'partial_update']:
            return ProductCreateSerializer

        return ProductSerializer

    @action(detail=False, methods=["get"], url_path="summary")
    def summary(self, request, organization_id=None):
        """
        Returns KPI summary metrics for the Products screen (Stock Value, Potential Sales Value,
        Profit to be made, Stock Requiring Attention). Supports optional ?warehouse=<uuid> filtering.
        """
        warehouse_param = request.query_params.get("warehouse")
        summary_data = get_inventory_summary(
            organization=self.organization,
            warehouse_id=warehouse_param,
            user=request.user,
        )
        serializer = InventorySummarySerializer(summary_data)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def perform_create(self, serializer):
        # The product itself is organization-wide; its opening stock lands in one
        # location, which must be one of the caller's (PRD §35).
        opening_location = serializer.validated_data.get("warehouse_id")
        if opening_location is not None:
            self.location_scope.require(opening_location)
        product = serializer.save(created_by=self.request.user, organization=self.organization)
        audit_record(
            action=AuditAction.PRODUCT_CREATED,
            organization=product.organization,
            actor=self.request.user,
            resource=product,
            context=AuditContext.from_request(self.request),
            metadata={"sku": product.sku}
        )

    def perform_update(self, serializer):
        old_instance = self.get_object()
        old_data = {
            "name": old_instance.name,
            "category_id": str(old_instance.category_id) if old_instance.category_id else None,
            "status": old_instance.status,
            "customer_sale_price": str(old_instance.customer_sale_price) if old_instance.customer_sale_price is not None else None
        }
        product = serializer.save()
        new_data = {
            "name": product.name,
            "category_id": str(product.category_id) if product.category_id else None,
            "status": product.status,
            "customer_sale_price": str(product.customer_sale_price) if product.customer_sale_price is not None else None
        }
        audit_record(
            action=AuditAction.PRODUCT_UPDATED,
            organization=product.organization,
            actor=self.request.user,
            resource=product,
            previous_values=old_data,
            new_values=new_data,
            context=AuditContext.from_request(self.request)
        )

    def destroy(self, request, *args, **kwargs):
        """
        Deletes a product if unreferenced. If the product is linked to existing transactions
        (invoices, stock movements, etc.), database PROTECT constraints trigger ProtectedError.
        Strategic Behavior (PRD §44):
        Instead of returning a raw 500 or blocking error, we catch ProtectedError and gracefully
        soft-archive the product, preserving historical ledgers while retiring it from active sale.
        """
        instance = self.get_object()
        try:
            was_active = instance.status != ProductStatusChoices.ARCHIVED
            org = instance.organization
            self.perform_destroy(instance)
            if was_active:
                release_usage(org, UsageMetric.PRODUCTS)
            return Response(status=status.HTTP_204_NO_CONTENT)
        except ProtectedError:
            archive_product(
                product=instance,
                user=request.user,
                reason="Archived due to existing records preventing deletion.",
            )
            return Response(
                {"detail": f"'{instance.name}' has existing records and was archived instead of deleted."},
                status=status.HTTP_200_OK
            )

    @action(detail=True, methods=["post"])
    def archive(self, request, pk=None, organization_id=None):
        """
        Explicitly soft-archive an active product (PRD §44).
        Excludes the product from active catalog searches and plan limit calculations.
        """
        instance = self.get_object()
        reason = request.data.get("reason", "Archived via API.")
        archive_product(product=instance, user=request.user, reason=reason)
        return Response({"detail": f"'{instance.name}' has been archived."}, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def restore(self, request, pk=None, organization_id=None):
        """
        Restore an archived product back to active status (PRD §44).
        Enforces plan quota checks before permitting reactivation.
        """
        instance = self.get_object()
        restore_product(product=instance, user=request.user)
        return Response({"detail": f"'{instance.name}' has been restored to active status."}, status=status.HTTP_200_OK)

    @extend_schema(
        tags=["Products"],
        summary="Search products by photo",
        description=(
            "Staff who don't know a product's name take or upload a photo of it; the closest products of this "
            "organization come back, most similar first.\n\n"
            "* `multipart/form-data` with `image` (JPEG/PNG/WebP, max 5 MB) and optional `limit` (1-20, default 5).\n"
            "* Runs on our own servers (an open-source image model); nothing is sent to another company.\n"
            "* `similarity` is 0-1 (1 = the same picture). Show the results as choices, not a single answer: it "
            "finds products that LOOK like the photo, so similar packs can rank close together.\n"
            "* Only products that have photos can be found, and only active ones. New photos become searchable "
            "within about a minute of upload.\n"
            "* `503 IMAGE_SEARCH_UNAVAILABLE` if the model can't be loaded: fall back to search by name.\n"
            "* Limited to 30 searches a minute per user (`429`).\n\n"
            "**Permission:** `VIEW_PRODUCTS`."
        ),
        request={"multipart/form-data": ImageSearchSerializer},
        responses={200: OpenApiTypes.OBJECT},
    )
    @action(
        detail=False, methods=["post"], url_path="search-by-image",
        parser_classes=[MultiPartParser, FormParser], throttle_classes=[ScopedRateThrottle],
    )
    def search_by_image(self, request, *args, **kwargs):
        from core.applications.products.image_search import search_by_image

        body = ImageSearchSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        upload = body.validated_data["image"]
        upload.seek(0)
        matches = search_by_image(self.organization, upload, limit=body.validated_data["limit"])
        products = {
            p.pk: p for p in Product.objects.filter(pk__in=[m.product_id for m in matches]).prefetch_related("images")
        }
        results = []
        for match in matches:
            product = products.get(match.product_id)
            if product is None:
                continue
            image = next((i for i in product.images.all() if i.pk == match.image_id), None)
            results.append({
                "product": {
                    "id": str(product.pk),
                    "name": product.name,
                    "sku": product.sku,
                    "customer_sale_price": str(product.customer_sale_price),
                    "unit_of_measurement": product.unit_of_measurement,
                },
                "similarity": match.similarity,
                "matched_image_url": request.build_absolute_uri(image.image.url) if image else None,
            })
        return Response({"results": results})

    def get_throttles(self):
        if getattr(self, "action", None) == "search_by_image":
            self.throttle_scope = "image_search"
        return super().get_throttles()


class ProductVariantViewSet(OrganizationScopedMixin, viewsets.ModelViewSet):
    """
    Organization-scoped management of individual Product Variants (PRD §13/§14).
    Enforces tenant boundaries and permission checks for dedicated sub-resource operations:
    GET/POST /api/organizations/{org_id}/products/{product_id}/variants/
    """
    permission_classes = [IsAuthenticated, ProductPermission]
    serializer_class = ProductVariantSerializer
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["name", "sku", "barcode"]
    ordering_fields = ["name", "customer_sale_price", "created_at"]
    ordering = ["name"]

    def get_queryset(self):
        """
        Returns variants scoped strictly to the current tenant organization and the parent product.
        """
        user = self.request.user
        if not user.is_authenticated or not self.organization:
            return ProductVariant.objects.none()

        qs = ProductVariant.objects.for_organization(self.organization)
        product_id = self.kwargs.get("product_id")
        if product_id:
            qs = qs.filter(product_id=product_id)
        return qs

    def perform_create(self, serializer):
        """
        Ensures the parent product exists within the active organization before attaching the variant.
        """
        product_id = self.kwargs.get("product_id")
        product = get_object_or_404(Product, id=product_id, organization=self.organization)
        serializer.save(product=product)



@product_image_schema
class ProductImageViewSet(
    OrganizationScopedMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """
    Product photos: /api/organizations/{org_id}/products/{product_id}/images/
    Upload (multipart), list, make main / reorder (PATCH), delete. Rules live in products.services.
    """

    permission_classes = [IsAuthenticated, ProductImagePermission]
    serializer_class = ProductImageSerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    pagination_class = None  # at most 10 per product
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def _product(self):
        if not hasattr(self, "_product_cache"):
            self._product_cache = get_object_or_404(
                Product, pk=self.kwargs.get("product_id"), organization=self.organization
            )
        return self._product_cache

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False) or not self.organization:
            return ProductImage.objects.none()
        return ProductImage.objects.filter(product=self._product()).order_by("sort_order", "-created_at")

    def create(self, request, *args, **kwargs):
        serializer = ProductImageSerializer(data=request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        image = add_product_image(
            product=self._product(),
            image=serializer.validated_data["image"],
            is_primary=serializer.validated_data.get("is_primary", False),
            sort_order=serializer.validated_data.get("sort_order"),
        )
        image = ProductImage.objects.get(pk=image.pk)  # ids come back in the same (dashed) form as list/retrieve
        return Response(
            ProductImageSerializer(image, context=self.get_serializer_context()).data, status=status.HTTP_201_CREATED
        )

    def partial_update(self, request, *args, **kwargs):
        body = ProductImageUpdateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        image = update_product_image(image=self.get_object(), **body.validated_data)
        return Response(ProductImageSerializer(image, context=self.get_serializer_context()).data)

    def destroy(self, request, *args, **kwargs):
        delete_product_image(image=self.get_object())
        return Response(status=status.HTTP_204_NO_CONTENT)


@category_schema
class CategoryViewSet(OrganizationScopedMixin, viewsets.ModelViewSet):
    """
    Tenant-scoped ViewSet for Product Categories.
    Supports search, ordering, active status filtering, and soft-deactivation fallback on protected delete.
    """
    permission_classes = [IsAuthenticated, CategoryPermission]
    serializer_class = CategorySerializer
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["name", "description"]
    ordering_fields = ["name", "created_at"]
    ordering = ["name"]

    def get_queryset(self):
        user = self.request.user
        if not user.is_authenticated or not self.organization:
            return Category.objects.none()

        qs = Category.objects.for_organization(self.organization)
        is_active = self.request.query_params.get("is_active")
        if is_active is not None:
            if is_active.lower() in ("true", "1"):
                qs = qs.filter(is_active=True)
            elif is_active.lower() in ("false", "0"):
                qs = qs.filter(is_active=False)
        return qs

    def perform_create(self, serializer):
        ensure_subscription_active(self.organization)
        serializer.save(organization=self.organization)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        try:
            self.perform_destroy(instance)
            return Response(status=status.HTTP_204_NO_CONTENT)
        except ProtectedError:
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            return Response(
                {"detail": f"Category '{instance.name}' is referenced and was deactivated instead of deleted."},
                status=status.HTTP_200_OK,
            )


@brand_schema
class BrandViewSet(OrganizationScopedMixin, viewsets.ModelViewSet):
    """
    Tenant-scoped ViewSet for Product Brands.
    Supports search, ordering, active status filtering, and soft-deactivation fallback on protected delete.
    """
    permission_classes = [IsAuthenticated, BrandPermission]
    serializer_class = BrandSerializer
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["name"]
    ordering_fields = ["name", "created_at"]
    ordering = ["name"]

    def get_queryset(self):
        user = self.request.user
        if not user.is_authenticated or not self.organization:
            return Brand.objects.none()

        qs = Brand.objects.for_organization(self.organization)
        is_active = self.request.query_params.get("is_active")
        if is_active is not None:
            if is_active.lower() in ("true", "1"):
                qs = qs.filter(is_active=True)
            elif is_active.lower() in ("false", "0"):
                qs = qs.filter(is_active=False)
        return qs

    def perform_create(self, serializer):
        ensure_subscription_active(self.organization)
        serializer.save(organization=self.organization)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        try:
            self.perform_destroy(instance)
            return Response(status=status.HTTP_204_NO_CONTENT)
        except ProtectedError:
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            return Response(
                {"detail": f"Brand '{instance.name}' is referenced and was deactivated instead of deleted."},
                status=status.HTTP_200_OK,
            )


class UnitCatalogView(APIView):
    """GET /api/units/: every unit of measure, its kind, and what it can convert to."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Products"],
        summary="Units of measure and allowed conversions",
        description=(
            "For the unit pickers on the product form. Each unit has a `kind` (count, weight, volume, length, "
            "packaging, other) and `converts_to`: the units a product with this BASE unit may also be sold in.\n\n"
            "* Pick the base unit first: the **smallest** unit the product is sold in (stock is counted in it).\n"
            "* Then offer only that unit's `converts_to` for the other units. A product counted in millilitres "
            "can also be sold by the litre, box, pack or carton; never by the kilogram or the metre.\n"
            "* `fixed_multiplier` is set for exact conversions (1 l = 1000 ml, 1 kg = 1000 g, 1 dozen = 12 pcs): "
            "fill it in and lock the field. Otherwise (packaging) ask how many base units it holds.\n\n"
            "The same rules are enforced when a product is saved (`400` on `unit_conversions`)."
        ),
        responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request):
        return Response(unit_catalog())


@extend_schema_view(
    list=extend_schema(
        tags=["Products"],
        summary="Variant attributes (Size, Colour, ...)",
        description=(
            "The organization's attributes, each with its options in order. Build the variant form from them: "
            "one dropdown per attribute, then send the chosen option ids as `option_ids` on the variant. "
            "**Permission:** `VIEW_PRODUCTS` to read, `MANAGE_CATEGORIES` to change."
        ),
    ),
    create=extend_schema(
        tags=["Products"], summary="Create an attribute",
        description="`{\"name\": \"Size\", \"option_values\": [\"S\", \"M\", \"L\"]}`. Names are unique (any case).",
    ),
    retrieve=extend_schema(tags=["Products"], summary="An attribute and its options"),
    partial_update=extend_schema(tags=["Products"], summary="Rename or reorder an attribute"),
    destroy=extend_schema(
        tags=["Products"], summary="Delete an attribute",
        description="Refused (`409 ATTRIBUTE_IN_USE`) while any variant uses one of its options.",
    ),
    add_option=extend_schema(
        tags=["Products"], summary="Add an option", request=AttributeOptionSerializer,
        responses={201: AttributeOptionSerializer},
    ),
    option=extend_schema(
        tags=["Products"], summary="Rename, reorder or delete an option",
        description="`PATCH {\"value\", \"sort_order\"}`, or `DELETE` (refused with `409 OPTION_IN_USE` while a "
                    "variant uses it). Renaming changes it on every variant that uses it.",
        request=AttributeOptionSerializer, responses={200: AttributeOptionSerializer, 204: None},
    ),
)
class ProductAttributeViewSet(OrganizationScopedMixin, viewsets.ModelViewSet):
    """/organizations/{id}/attributes/: variant attributes and their options."""

    permission_classes = [IsAuthenticated, AttributePermission]
    serializer_class = ProductAttributeSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    pagination_class = None

    def get_queryset(self):
        if not self.request.user.is_authenticated or not self.organization:
            return ProductAttribute.objects.none()
        return ProductAttribute.objects.filter(organization=self.organization).prefetch_related("options")

    def perform_create(self, serializer):
        ensure_subscription_active(self.organization)
        serializer.save(organization=self.organization)

    def destroy(self, request, *args, **kwargs):
        attribute = self.get_object()
        if ProductVariant.objects.filter(options__attribute=attribute).exists():
            raise BusinessRuleError(
                "ATTRIBUTE_IN_USE", f"Variants use {attribute.name}. Remove it from them first.",
                status_code=status.HTTP_409_CONFLICT,
            )
        attribute.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"], url_path="options")
    def add_option(self, request, *args, **kwargs):
        attribute = self.get_object()
        serializer = AttributeOptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        value = serializer.validated_data["value"]
        if attribute.options.filter(value__iexact=value).exists():
            raise ValidationError({"value": [f"{attribute.name} already has {value!r}."]})
        default_order = (attribute.options.order_by("-sort_order").values_list("sort_order", flat=True).first() or 0) + 1
        option = serializer.save(attribute=attribute, sort_order=serializer.validated_data.get("sort_order", default_order))
        return Response(AttributeOptionSerializer(option).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["patch", "delete"], url_path=r"options/(?P<option_id>[0-9a-fA-F-]{32,36})")
    def option(self, request, option_id=None, *args, **kwargs):
        attribute = self.get_object()
        option = get_object_or_404(AttributeOption, pk=option_id, attribute=attribute)
        if request.method == "DELETE":
            if option.variants.exists():
                raise BusinessRuleError(
                    "OPTION_IN_USE", f"Variants use {attribute.name} {option.value}. Remove it from them first.",
                    status_code=status.HTTP_409_CONFLICT,
                )
            option.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        serializer = AttributeOptionSerializer(option, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        value = serializer.validated_data.get("value")
        if value and attribute.options.exclude(pk=option.pk).filter(value__iexact=value).exists():
            raise ValidationError({"value": [f"{attribute.name} already has {value!r}."]})
        serializer.save()
        return Response(serializer.data)
