from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.staticfiles.urls import staticfiles_urlpatterns
from django.urls import include
from django.urls import path
from django.views import defaults as default_views
from django.views.generic import TemplateView
from drf_spectacular.views import SpectacularAPIView
from drf_spectacular.views import SpectacularSwaggerView

urlpatterns = [
    path("", TemplateView.as_view(template_name="pages/home.html"), name="home"),
    path(
        "about/",
        TemplateView.as_view(template_name="pages/about.html"),
        name="about",
    ),
    # Django Admin, use {% url 'admin:index' %}
    path(settings.ADMIN_URL, admin.site.urls),
    # User management
    path("users/", include("core.applications.users.urls", namespace="users")),
    path("accounts/", include("allauth.urls")),
    # Your stuff: custom urls includes go here
    # ...
    # Media files
    *static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT),
]
if settings.DEBUG:
    # Static file serving when using Gunicorn + Uvicorn for local web socket development
    urlpatterns += staticfiles_urlpatterns()

# API URLS
urlpatterns += [
    # API base url
    # path("api/", include("config.api_router")),
    path(
        "api/",
        include(
            "core.applications.users.api.routers",
            namespace="users-api",
        ),
    ),
    path(
        "api/", include(
            "core.applications.invoice.api.routers",
            namespace="organization-invoices",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.sales.api.routers",
            namespace="sales",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.products.api.routers",
            namespace="products",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.inventory.api.routers",
            namespace="inventory",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.purchase.api.routers",
            namespace="purchase",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.vendors.api.routers",
            namespace="vendors",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.warehouse.api.routers",
            namespace="warehouse",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.customers.api.routers",
            namespace="customers",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.transactions.api.routers",
            namespace="transactions",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.subscriptions.api.routers",
            namespace="billing",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.expenses.api.routers",
            namespace="expenses",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.payment.api.routers",
            namespace="payments",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.dashboard.api.routers",
            namespace="dashboard",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.report.api.routers",
            namespace="report",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.notification.api.routers",
            namespace="notifications",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.approvals.api.routers",
            namespace="approvals",
        ),
    ),
    path(
        "api/",
        include(
            "core.applications.business.api.routers",
            namespace="business",
        ),
    ),
    path("api/auth/", include("core.applications.users.api.jwt")),
    # No /api/auth-token/: DRF's never-expiring tokens would bypass sign-in sessions
    # (idle sign-out, logout everywhere, revocation on password change). Log in with
    # /api/auth/jwt/login/ or /api/auth/google/.
    path("api/schema/", SpectacularAPIView.as_view(), name="api-schema"),
    path(
        "api/docs/",
        SpectacularSwaggerView.as_view(url_name="api-schema"),
        name="api-docs",
    ),
]

if settings.DEBUG:
    # This allows the error pages to be debugged during development, just visit
    # these url in browser to see how these error pages look like.
    urlpatterns += [
        path(
            "400/",
            default_views.bad_request,
            kwargs={"exception": Exception("Bad Request!")},
        ),
        path(
            "403/",
            default_views.permission_denied,
            kwargs={"exception": Exception("Permission Denied")},
        ),
        path(
            "404/",
            default_views.page_not_found,
            kwargs={"exception": Exception("Page not Found")},
        ),
        path("500/", default_views.server_error),
    ]
    if "debug_toolbar" in settings.INSTALLED_APPS:
        import debug_toolbar

        urlpatterns = [
            path("__debug__/", include(debug_toolbar.urls)),
            *urlpatterns,
        ]
