from __future__ import annotations

from django.conf import settings
from rest_framework.routers import DefaultRouter
from rest_framework.routers import SimpleRouter

from core.applications.approvals.api.views import ApprovalRequestViewSet, ApprovalRuleViewSet

router = DefaultRouter() if settings.DEBUG else SimpleRouter()
router.register(
    r"organizations/(?P<organization_id>[0-9a-fA-F-]{32,36})/approvals",
    ApprovalRequestViewSet,
    basename="organization-approvals",
)
router.register(
    r"organizations/(?P<organization_id>[0-9a-fA-F-]{32,36})/approval-rules",
    ApprovalRuleViewSet,
    basename="organization-approval-rules",
)

app_name = "approvals"
urlpatterns = router.urls
