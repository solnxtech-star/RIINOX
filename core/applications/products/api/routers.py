from django.conf import settings
from django.urls import path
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

router = DefaultRouter() if settings.DEBUG else SimpleRouter()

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
urlpatterns = [
    path("units/", UnitCatalogView.as_view(), name="units"),
    *router.urls,
]
