from __future__ import annotations

from django.conf import settings
from django.urls import re_path
from rest_framework.routers import DefaultRouter
from rest_framework.routers import SimpleRouter

from core.applications.business.api.views import (
    BusinessSettingsView,
    NumberingView,
    TaxCategoryViewSet,
    TillSettingsView,
)

ORG = r"organizations/(?P<organization_id>[0-9a-fA-F-]{32,36})"

router = DefaultRouter() if settings.DEBUG else SimpleRouter()
router.register(rf"{ORG}/tax-categories", TaxCategoryViewSet, basename="organization-tax-categories")

app_name = "business"
urlpatterns = [
    re_path(rf"^{ORG}/business-settings/$", BusinessSettingsView.as_view(), name="business-settings"),
    re_path(rf"^{ORG}/business-settings/till/$", TillSettingsView.as_view(), name="business-settings-till"),
    re_path(rf"^{ORG}/business-settings/numbering/(?P<document_type>[a-z_]+)/$", NumberingView.as_view(),
            name="business-settings-numbering"),
    *router.urls,
]
