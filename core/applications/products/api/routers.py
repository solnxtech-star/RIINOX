from django.conf import settings
from django.db import transaction
from django.urls import path
from django.urls import re_path
from rest_framework.routers import DefaultRouter, SimpleRouter
from core.applications.products.api.views import (
    BrandViewSet,
    CategoryViewSet,
    ProductAttributeViewSet,
    ProductImageViewSet,
    ProductViewSet,
    ProductVariantViewSet,
    UnitCatalogView,
)
from core.applications.products.api.import_views import ProcessImportImagesView
from core.applications.products.api.import_views import ProductImportViewSet


router = DefaultRouter() if settings.DEBUG else SimpleRouter()

# Registered before products so "imports" isn't read as a product id.
router.register(
    r"organizations/(?P<organization_id>[0-9a-fA-F-]{32,36})/products/imports",
    ProductImportViewSet,
    basename="organization-product-imports",
)

router.register(
    r"organizations/(?P<organization_id>[0-9a-fA-F-]{32,36})/products",
    ProductViewSet,
    basename="organization-products",
)

router.register(
    r"organizations/(?P<organization_id>[0-9a-fA-F-]{32,36})/products/(?P<product_id>[0-9a-fA-F-]{32,36})/variants",
    ProductVariantViewSet,
    basename="organization-product-variants",
)

router.register(
    r"organizations/(?P<organization_id>[0-9a-fA-F-]{32,36})/products/(?P<product_id>[0-9a-fA-F-]{32,36})/images",
    ProductImageViewSet,
    basename="organization-product-images",
)

router.register(
    r"organizations/(?P<organization_id>[0-9a-fA-F-]{32,36})/categories",
    CategoryViewSet,
    basename="organization-categories",
)

router.register(
    r"organizations/(?P<organization_id>[0-9a-fA-F-]{32,36})/brands",
    BrandViewSet,
    basename="organization-brands",
)

router.register(
    r"organizations/(?P<organization_id>[0-9a-fA-F-]{32,36})/attributes",
    ProductAttributeViewSet,
    basename="organization-product-attributes",
)

app_name = "products"
# Fetching photos commits each photo in its own short transaction (no ATOMIC_REQUESTS), so a
# long batch never holds locks and finished photos survive a cut-off request.
_process_import_images = transaction.non_atomic_requests(ProcessImportImagesView.as_view())

urlpatterns = [
    path("units/", UnitCatalogView.as_view(), name="units"),
    re_path(
        r"^organizations/(?P<organization_id>[0-9a-fA-F-]{32,36})/products/imports/(?P<pk>[0-9a-fA-F-]{32,36})"
        r"/process-images/$",
        _process_import_images,
        name="product-import-process-images",
    ),
    *router.urls,
]
