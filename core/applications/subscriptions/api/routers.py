from __future__ import annotations

from django.db import transaction
from django.urls import path
from rest_framework.routers import SimpleRouter

from core.applications.subscriptions.api.views import BillingWebhookView
from core.applications.subscriptions.api.views import OrganizationBillingViewSet
from core.applications.subscriptions.api.views import PlanCatalogueView

router = SimpleRouter()
router.register(
    # Same organization-id pattern as the other apps: with or without dashes.
    r"organizations/(?P<organization_id>[0-9a-fA-F-]{32,36})/billing",
    OrganizationBillingViewSet,
    basename="organization-billing",
)

app_name = "billing"
urlpatterns = [
    path("billing/plans/", PlanCatalogueView.as_view(), name="plans"),
    path("billing/webhooks/<slug:provider>/", BillingWebhookView.as_view(), name="webhook"),
    *router.urls,
]

# Billing manages its own transactions and must NOT run inside ATOMIC_REQUESTS:
# * checkout commits its PENDING payment row BEFORE calling the provider, so a webhook
#   can never arrive for a reference we don't know, and a failure after the provider
#   call can't roll back a payment the provider already knows about;
# * a webhook is stored and committed at once, so Paystack gets its 200 only after the
#   event is durable;
# * every command (cancel, resume, ...) takes the subscription row lock in its own
#   short transaction (services.lifecycle), instead of holding it for the whole request.
for _pattern in urlpatterns:
    transaction.non_atomic_requests(_pattern.callback)
