# ruff: noqa: ERA001, E501
"""Base settings to build other settings files upon."""

import ssl
from datetime import timedelta
from pathlib import Path

import environ
from corsheaders.defaults import default_headers
from django.templatetags.static import static
from rest_framework.permissions import AllowAny
from rest_framework.permissions import IsAdminUser
from rest_framework.permissions import IsAuthenticated

BASE_DIR = Path(__file__).resolve(strict=True).parent.parent.parent
# core/
APPS_DIR = BASE_DIR / "core"
env = environ.Env()

READ_DOT_ENV_FILE = env.bool("DJANGO_READ_DOT_ENV_FILE", default=False)
if READ_DOT_ENV_FILE:
    # OS environment variables take precedence over variables from .env
    env.read_env(str(BASE_DIR / ".env"))

# GENERAL
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#debug
DEBUG = env.bool("DJANGO_DEBUG", False)
# Local time zone. Choices are
# http://en.wikipedia.org/wiki/List_of_tz_zones_by_name
# though not all of them may be available with every OS.
# In Windows, this must be set to your system time zone.
TIME_ZONE = "UTC"
# https://docs.djangoproject.com/en/dev/ref/settings/#language-code
LANGUAGE_CODE = "en-us"
# https://docs.djangoproject.com/en/dev/ref/settings/#languages
# from django.utils.translation import gettext_lazy as _
# LANGUAGES = [
#     ('en', _('English')),
#     ('fr-fr', _('French')),
#     ('pt-br', _('Portuguese')),
# ]
# https://docs.djangoproject.com/en/dev/ref/settings/#site-id
SITE_ID = 1
# https://docs.djangoproject.com/en/dev/ref/settings/#use-i18n
USE_I18N = True
# https://docs.djangoproject.com/en/dev/ref/settings/#use-tz
USE_TZ = True
# https://docs.djangoproject.com/en/dev/ref/settings/#locale-paths
LOCALE_PATHS = [str(BASE_DIR / "locale")]

# DATABASES
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#databases
DATABASES = {"default": env.db("DATABASE_URL")}
DATABASES["default"]["ATOMIC_REQUESTS"] = True
# https://docs.djangoproject.com/en/stable/ref/settings/#std:setting-DEFAULT_AUTO_FIELD
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# URLS
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#root-urlconf
ROOT_URLCONF = "config.urls"
# https://docs.djangoproject.com/en/dev/ref/settings/#wsgi-application
WSGI_APPLICATION = "config.wsgi.application"

# APPS
# ------------------------------------------------------------------------------
DJANGO_APPS = [
    "unfold",
    "unfold.contrib.filters",
    "unfold.contrib.forms",
    "unfold.contrib.inlines",
    "unfold.contrib.import_export",
    "unfold.contrib.simple_history",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.sites",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.admin",
    "django.forms",
]
THIRD_PARTY_APPS = [
    "crispy_forms",
    "crispy_bootstrap5",
    "allauth",
    "allauth.account",
    "allauth.mfa",
    "allauth.socialaccount",
    "django_celery_beat",
    "rest_framework",
    "rest_framework.authtoken",
    "corsheaders",
    "drf_spectacular",
    "django_countries",
    "django_filters",
    "cloudinary",
    "cloudinary_storage",
    "channels",
]

LOCAL_APPS = [
    "core.seeding",
    "core.applications.users",
    "core.applications.invoice",
    "core.applications.payment",
    "core.applications.report",
    "core.applications.products",
    "core.applications.vendors",
    "core.applications.warehouse",
    "core.applications.inventory",
    "core.applications.purchase",
    "core.applications.transactions",
    "core.applications.subscriptions",
    "core.applications.sales",
    "core.applications.notification",
    "core.applications.customers",
    "core.applications.expenses",
    "core.applications.dashboard",
    "core.applications.approvals",
    "core.applications.business",
]
# https://docs.djangoproject.com/en/dev/ref/settings/#installed-apps
INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

# MIGRATIONS
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#migration-modules
MIGRATION_MODULES = {"sites": "core.contrib.sites.migrations"}

# AUTHENTICATION
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#authentication-backends
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
# https://docs.djangoproject.com/en/dev/ref/settings/#auth-user-model
AUTH_USER_MODEL = "users.User"
# https://docs.djangoproject.com/en/dev/ref/settings/#login-redirect-url
LOGIN_REDIRECT_URL = "users:redirect"
# https://docs.djangoproject.com/en/dev/ref/settings/#login-url
LOGIN_URL = "account_login"

# PASSWORDS
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#password-hashers
PASSWORD_HASHERS = [
    # https://docs.djangoproject.com/en/dev/topics/auth/passwords/#using-argon2-with-django
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
]
# https://docs.djangoproject.com/en/dev/ref/settings/#auth-password-validators
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# MIDDLEWARE
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#middleware
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # Per-request memo for answers that can't change mid-request (core/helper/request_memo.py).
    "core.helper.request_memo.RequestMemoMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
]

# STATIC
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#static-root
STATIC_ROOT = str(BASE_DIR / "staticfiles")
# https://docs.djangoproject.com/en/dev/ref/settings/#static-url
STATIC_URL = "/static/"
# https://docs.djangoproject.com/en/dev/ref/contrib/staticfiles/#std:setting-STATICFILES_DIRS
STATICFILES_DIRS = [str(APPS_DIR / "static")]
# https://docs.djangoproject.com/en/dev/ref/contrib/staticfiles/#staticfiles-finders
STATICFILES_FINDERS = [
    "django.contrib.staticfiles.finders.FileSystemFinder",
    "django.contrib.staticfiles.finders.AppDirectoriesFinder",
]

# MEDIA
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#media-root
MEDIA_ROOT = str(APPS_DIR / "media")
# https://docs.djangoproject.com/en/dev/ref/settings/#media-url
MEDIA_URL = "/media/"

# TEMPLATES
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#templates
TEMPLATES = [
    {
        # https://docs.djangoproject.com/en/dev/ref/settings/#std:setting-TEMPLATES-BACKEND
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        # https://docs.djangoproject.com/en/dev/ref/settings/#dirs
        "DIRS": [str(APPS_DIR / "templates")],
        # https://docs.djangoproject.com/en/dev/ref/settings/#app-dirs
        "APP_DIRS": True,
        "OPTIONS": {
            # https://docs.djangoproject.com/en/dev/ref/settings/#template-context-processors
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.template.context_processors.i18n",
                "django.template.context_processors.media",
                "django.template.context_processors.static",
                "django.template.context_processors.tz",
                "django.contrib.messages.context_processors.messages",
                "core.applications.users.context_processors.allauth_settings",
            ],
        },
    },
]

# https://docs.djangoproject.com/en/dev/ref/settings/#form-renderer
FORM_RENDERER = "django.forms.renderers.TemplatesSetting"

# http://django-crispy-forms.readthedocs.io/en/latest/install.html#template-packs
CRISPY_TEMPLATE_PACK = "bootstrap5"
CRISPY_ALLOWED_TEMPLATE_PACKS = "bootstrap5"

# FIXTURES
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#fixture-dirs
FIXTURE_DIRS = (str(APPS_DIR / "fixtures"),)

# SECURITY
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#session-cookie-httponly
SESSION_COOKIE_HTTPONLY = True
# https://docs.djangoproject.com/en/dev/ref/settings/#csrf-cookie-httponly
CSRF_COOKIE_HTTPONLY = True
# https://docs.djangoproject.com/en/dev/ref/settings/#x-frame-options
X_FRAME_OPTIONS = "DENY"

# EMAIL
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#email-backend
EMAIL_BACKEND = env(
    "DJANGO_EMAIL_BACKEND",
    default="django.core.mail.backends.smtp.EmailBackend",
)
# https://docs.djangoproject.com/en/dev/ref/settings/#email-timeout
EMAIL_TIMEOUT = 5

# ADMIN
# ------------------------------------------------------------------------------
# Django Admin URL.
ADMIN_URL = "admin/"
# https://docs.djangoproject.com/en/dev/ref/settings/#admins
ADMINS = [("""Douglas Chiemela""", "mastergentility5@gmail.com")]
# https://docs.djangoproject.com/en/dev/ref/settings/#managers
MANAGERS = ADMINS
# https://cookiecutter-django.readthedocs.io/en/latest/settings.html#other-environment-settings
# Force the `admin` sign in process to go through the `django-allauth` workflow
DJANGO_ADMIN_FORCE_ALLAUTH = env.bool("DJANGO_ADMIN_FORCE_ALLAUTH", default=False)

# LOGGING
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#logging
# See https://docs.djangoproject.com/en/dev/topics/logging for
# more details on how to customize your logging configuration.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "%(levelname)s %(asctime)s %(module)s %(process)d %(thread)d %(message)s",
        },
    },
    "handlers": {
        "console": {
            "level": "DEBUG",
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {"level": "INFO", "handlers": ["console"]},
}

REDIS_URL = env("REDIS_URL", default="redis://redis:6379/0")
REDIS_SSL = REDIS_URL.startswith("rediss://")

# Celery
# ------------------------------------------------------------------------------
if USE_TZ:
    # https://docs.celeryq.dev/en/stable/userguide/configuration.html#std:setting-timezone
    CELERY_TIMEZONE = TIME_ZONE
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#std:setting-broker_url
CELERY_BROKER_URL = REDIS_URL
# THE switch for background work. false (default): there is no Celery worker; jobs run inside
# the request, in small steps (e.g. product-import photos are fetched in batches the page asks
# for). true: a Celery worker runs (`celery -A config.celery_app worker -Q celery,imports`), and
# slow jobs (imports, photo downloads) are queued and run there, with retries and notifications.
# Flipping it needs no code change. Scheduled jobs (beat: billing renewals, cart expiry, ...)
# still need a beat process or a cron job either way.
BACKGROUND_WORKER_ENABLED = env.bool("BACKGROUND_WORKER_ENABLED", default=False)
# Follows the switch: without a worker, Celery tasks run inline instead of waiting in Redis for a
# worker that doesn't exist. Only set CELERY_TASK_ALWAYS_EAGER yourself to override that.
CELERY_TASK_ALWAYS_EAGER = env.bool("CELERY_TASK_ALWAYS_EAGER", default=not BACKGROUND_WORKER_ENABLED)
# Slow, bulky jobs get their own queue, so a big import never delays emails or notifications.
# At scale, run separate workers per queue (e.g. `-Q imports` on its own machines).
CELERY_TASK_ROUTES = {
    "products.run_product_import": {"queue": "imports"},
    "products.process_import_images": {"queue": "imports"},
    "products.resume_import_images": {"queue": "imports"},
}
# A failing job must never fail the user's request when it runs inline.
CELERY_TASK_EAGER_PROPAGATES = False
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#redis-backend-use-ssl
CELERY_BROKER_USE_SSL = {"ssl_cert_reqs": ssl.CERT_NONE} if REDIS_SSL else None
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#std:setting-result_backend
CELERY_RESULT_BACKEND = REDIS_URL
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#redis-backend-use-ssl
CELERY_REDIS_BACKEND_USE_SSL = CELERY_BROKER_USE_SSL
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#result-extended
CELERY_RESULT_EXTENDED = True
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#result-backend-always-retry
# https://github.com/celery/celery/pull/6122
CELERY_RESULT_BACKEND_ALWAYS_RETRY = True
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#result-backend-max-retries
CELERY_RESULT_BACKEND_MAX_RETRIES = 10
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#std:setting-accept_content
CELERY_ACCEPT_CONTENT = ["json"]
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#std:setting-task_serializer
CELERY_TASK_SERIALIZER = "json"
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#std:setting-result_serializer
CELERY_RESULT_SERIALIZER = "json"
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#task-time-limit
# TODO: set to whatever value is adequate in your circumstances
CELERY_TASK_TIME_LIMIT = 5 * 60
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#task-soft-time-limit
# TODO: set to whatever value is adequate in your circumstances
CELERY_TASK_SOFT_TIME_LIMIT = 60
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#beat-scheduler
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#worker-send-task-events
CELERY_WORKER_SEND_TASK_EVENTS = True
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#std-setting-task_send_sent_event
CELERY_TASK_SEND_SENT_EVENT = True
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#worker-hijack-root-logger
CELERY_WORKER_HIJACK_ROOT_LOGGER = False
# django-allauth
# ------------------------------------------------------------------------------
ACCOUNT_ALLOW_REGISTRATION = env.bool("DJANGO_ACCOUNT_ALLOW_REGISTRATION", True)
# https://docs.allauth.org/en/latest/account/configuration.html
ACCOUNT_LOGIN_METHODS = {"email"}
# https://docs.allauth.org/en/latest/account/configuration.html
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
# https://docs.allauth.org/en/latest/account/configuration.html
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
# https://docs.allauth.org/en/latest/account/configuration.html
ACCOUNT_EMAIL_VERIFICATION = "mandatory"
# https://docs.allauth.org/en/latest/account/configuration.html
ACCOUNT_ADAPTER = "core.applications.users.adapters.AccountAdapter"
# https://docs.allauth.org/en/latest/account/forms.html
ACCOUNT_FORMS = {"signup": "core.applications.users.forms.UserSignupForm"}
# https://docs.allauth.org/en/latest/socialaccount/configuration.html
SOCIALACCOUNT_ADAPTER = "core.applications.users.adapters.SocialAccountAdapter"
# https://docs.allauth.org/en/latest/socialaccount/configuration.html
SOCIALACCOUNT_FORMS = {"signup": "core.applications.users.forms.UserSocialSignupForm"}

# django-rest-framework
# -------------------------------------------------------------------------------
# django-rest-framework - https://www.django-rest-framework.org/api-guide/settings/
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        # Session-backed JWTs only (users.sessions). DRF's TokenAuthentication is deliberately
        # absent: its tokens never expire and would bypass every session rule.
        "core.helper.authentications.CustomJWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "core.helper.custom_exceptions.api_exception_handler",

    "DEFAULT_PAGINATION_CLASS": "core.helper.pagination.CustomPagination",
    "PAGE_SIZE": 10,

    "DEFAULT_THROTTLE_RATES": {
        "invitation_lookup": "30/min",
        "invitation_accept": "10/min",
        # Per IP. A real person signs in with Google a few times a day at most.
        "google_login": "20/min",
        # Per IP. Emailing a 6-digit code (sign-up, resend, forgot password, email reset).
        "auth_code_send": "5/min",
        # Per IP. Checking a code or a current password. Codes also die after 5 wrong tries.
        "auth_code_verify": "10/min",
        # Each checkout creates a provider session; legitimate use is a handful.
        "billing_checkout": "10/min",
        # Cancel, resume, switch to Free, change the default card.
        "billing_manage": "20/min",
        # Search by photo runs the image model in the request: per user.
        "image_search": "30/min",
        "product_import": "30/hour",
        "product_import_images": "120/min",
        # Per source IP: providers deliver in bursts, forged traffic is refused at
        # signature check but still costs a request.
        "billing_webhook": "600/min",
    },
    "NUM_PROXIES": 1,

}

# django-cors-headers - https://github.com/adamchainz/django-cors-headers#setup
CORS_URLS_REGEX = r"^/api/.*$"
CORS_ALLOW_CREDENTIALS = True
CORS_ALLOWED_ORIGINS = env.list(
    "CORS_ALLOWED_ORIGINS",
    default=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ],
)
CORS_ALLOW_HEADERS = (
    *default_headers,
    "x-organization-id",
)

CSRF_TRUSTED_ORIGINS = env.list(
    "CSRF_TRUSTED_ORIGINS",
    default=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ],
)

# By Default swagger ui is available only to admin user(s). You can change permission classes to change that
# See more configuration options at https://drf-spectacular.readthedocs.io/en/latest/settings.html#settings
SPECTACULAR_SETTINGS = {
    "TITLE": "RIINOX API",
    "DESCRIPTION": (
        "Backend API for RIINOX (inventory, sales, invoices, purchases, expenses, dashboard, notifications).\n\n"
        "**Conventions used by every endpoint**\n"
        "- **Auth:** `POST /api/auth/jwt/login/` returns `access` and `refresh`; send "
        "`Authorization: Bearer <access>`.\n"
        "- **Organization:** business data lives under `/api/organizations/{organization_id}/...`. A caller "
        "who isn't an active member gets `404` (the API never reveals other organizations).\n"
        "- **Branches (locations):** list endpoints accept `?location=<id>`; members limited to some branches "
        "only ever see theirs, and another branch's id is `403 LOCATION_ACCESS_DENIED`.\n"
        "- **Pagination:** `{count, total_pages, current_page, page_size, next, previous, results}`; "
        "`?page=` and `?page_size=` (max 100).\n"
        "- **Errors:** always `{\"code\", \"detail\"}`; validation errors add `errors` keyed by field "
        "(`{\"code\": \"VALIDATION_ERROR\", \"detail\": \"Invalid input.\", \"errors\": {\"amount\": [\"...\"]}}`). "
        "Branch on `code`, never on the `detail` text.\n"
        "- **Money** is a string with 2 decimals (`\"45000.00\"`); ids are UUID strings (users: integers).\n"
        "- **Live notifications:** a WebSocket, documented on `GET .../notifications/` (Notifications tag)."
    ),
    "VERSION": "1.0.0",
    "SERVE_PERMISSIONS": ["rest_framework.permissions.AllowAny"],
    "SCHEMA_PATH_PREFIX": "/api/",
    "ENUM_NAME_OVERRIDES": {
        "ProductImportStatusEnum": "core.applications.products.models.ProductImportStatus",
        "ApprovalActionEnum": "core.applications.approvals.models.ApprovalAction",
        "TaxConfigEnum": "core.helper.enums.TaxConfigChoices",
        "ApprovalAskActionEnum": "core.applications.approvals.models.ASK_FIRST_CHOICES",
        "ApprovalStatusEnum": "core.applications.approvals.models.ApprovalStatus",
        "PurchaseSendChannelEnum": "core.applications.purchase.models.PurchaseSendChannel",
        "SupplierResponseEnum": "core.applications.purchase.models.SupplierResponse",
        "PurchaseApprovalStatusEnum": "core.applications.purchase.models.PurchaseApprovalStatus",
    },
    "COMPONENT_SPLIT_REQUEST": True,
    "SWAGGER_UI_SETTINGS": {
        "persistAuthorization": True,
    },
    "MAP_DJANGO_FIELD_TO_OPENAPI_TYPE": {
        "rest_framework.fields.UUIDField": {"type": "string"},
        "django.db.models.fields.UUIDField": {"type": "string"}
    },
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "core.helper.openapi.remove_uuid_format"
    ]
}
# Your stuff...
# ------------------------------------------------------------------------------

API_VERSION = env("API_VERSION", default="v1")
# Djoser
DJOSER = {
    "SERIALIZERS": {
        "user_create": "core.applications.users.api.serializers.user_serializers.CustomUserCreateSerializer",
        "user": "core.applications.users.api.serializers.user_serializers.CustomUserSerializer",
        "current_user": "core.applications.users.api.serializers.user_serializers.GetUser",
        "password_reset_confirm": "core.applications.users.api.serializers.user_serializers.PasswordResetConfirmSerializer",
        "password_reset_confirm_retype": "core.applications.users.api.serializers.user_serializers.PasswordResetConfirmRetypeSerializer",
        "username_reset": "djoser.serializers.SendEmailResetSerializer",
        "username_reset_confirm": "core.applications.users.api.serializers.user_serializers.UsernameResetConfirmSerializer",
        "username_reset_confirm_retype": "core.applications.users.api.serializers.user_serializers.UsernameResetConfirmRetypeSerializer",
        "activation": "core.applications.users.api.serializers.user_serializers.ActivationSerializer",
    },
    "PASSWORD_RESET_CONFIRM_URL": "password/reset/confirm/{uid}/{token}",
    "ACTIVATION_URL": "activate/{uid}/{token}",
    "SEND_ACTIVATION_EMAIL": True,
    "SEND_CONFIRMATION_EMAIL": True,
    "PASSWORD_CHANGED_EMAIL_CONFIRMATION": True,
    "USERNAME_CHANGED_EMAIL_CONFIRMATION": True,
    # "USER_CREATE_PASSWORD_RETYPE": True,
    "SET_PASSWORD_RETYPE": True,
    "PASSWORD_RESET_CONFIRM_RETYPE": True,
    "EMAIL": {
        "activation": "core.applications.users.email.ActivationEmail",
        "confirmation": "core.applications.users.email.ConfirmationEmail",
        "password_reset": "core.applications.users.email.PasswordResetEmail",
        "password_changed_confirmation": "core.applications.users.email.PasswordChangedConfirmationEmail",
        "username_changed_confirmation": "core.applications.users.email.UsernameChangedConfirmationEmail",
        "username_reset": "core.applications.users.email.UsernameResetEmail",
    },
}


# permissions
PERMISSIONS = {
    "default": [IsAuthenticated],
    "user": [IsAuthenticated],
    "user_create": [AllowAny],
    "user_list": [IsAuthenticated],
    "user_delete": [IsAdminUser],
    "get_by_email": [IsAuthenticated],
    "activation": [AllowAny],
    "password_reset": [AllowAny],
    "password_reset_confirm": [AllowAny],
    "set_password": [IsAuthenticated],
    "set_username": [IsAuthenticated],
    "username_reset": [AllowAny],
    "username_reset_confirm": [AllowAny],
}

# JSON Web Token authentication
# Sign-in sessions (core.applications.users.sessions). Every login opens a server-side
# session in the cache (Redis): requests check it, refresh tokens rotate against it, and
# logout / password change / reuse of a stolen refresh token end it at once. Access
# tokens are short and carry the session id; refresh tokens last at most
# REFRESH_TOKEN_LIFETIME (the session's maximum age), and a session idle for
# SESSION_IDLE_TIMEOUT_MINUTES ends. Redis must persist to disk (AOF/RDB) and must not
# evict these keys (maxmemory-policy noeviction or volatile-*), or users get signed out.
SIMPLE_JWT = {
    "AUTH_HEADER_TYPES": ("Bearer",),
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env.int("JWT_ACCESS_TOKEN_MINUTES", default=15)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=env.int("SESSION_MAX_AGE_DAYS", default=30)),
    "AUTH_TOKEN_CLASSES": ("core.applications.users.session_tokens.SessionAccessToken",),
    "TOKEN_OBTAIN_SERIALIZER": "core.applications.users.api.serializers.user_serializers.CustomTokenObtainPairSerializer",
    "TOKEN_REFRESH_SERIALIZER": "core.applications.users.api.serializers.user_serializers.SessionRefreshSerializer",
    "TOKEN_VERIFY_SERIALIZER": "core.applications.users.api.serializers.user_serializers.SessionVerifySerializer",
}
SESSION_IDLE_TIMEOUT_MINUTES = env.int("SESSION_IDLE_TIMEOUT_MINUTES", default=20)
# Two tabs refreshing at once: the second gets the first's new tokens within this window.
SESSION_REFRESH_GRACE_SECONDS = env.int("SESSION_REFRESH_GRACE_SECONDS", default=30)
# Activity is recorded at most this often per session (one cache write a minute, not per request).
SESSION_TOUCH_INTERVAL_SECONDS = env.int("SESSION_TOUCH_INTERVAL_SECONDS", default=60)


FRONTEND_URL = env("FRONTEND_URL", default="http://localhost:3000")

# Sign in with Google (POST /api/auth/google/). The OAuth "Web application" client id(s)
# from Google Cloud Console, comma-separated (e.g. one per environment). Empty = Google
# sign-in is switched off and the endpoint answers 503 GOOGLE_SIGN_IN_NOT_CONFIGURED.
GOOGLE_OAUTH_CLIENT_IDS = env.list("GOOGLE_OAUTH_CLIENT_IDS", default=[])
PROJECT_NAME = "Invoice Management"
COMPANY_NAME = "Riinox"

UNFOLD = {
    "SITE_TITLE": "Riinox Admin",
    "SITE_HEADER": "Riinox",
    "SITE_SUBHEADER": "Stock & Warehouse Control",
    # "SITE_ICON": {
    #     "light": lambda request: static("icons/icon-light.svg"),
    #     "dark": lambda request: static("icons/icon-dark.svg"),
    # },
    # "SITE_LOGO": {
    #     "light": lambda request: static("logo-light.svg"),
    #     "dark": lambda request: static("logo-dark.svg"),
    # },
    # "SITE_FAVICONS": [
    #     {"rel": "icon", "sizes": "32x32", "href": lambda request: static("favicon.ico")},
    # ],
    "DASHBOARD_CALLBACK": "core.admin_dashboard.dashboard.dashboard_callback",
}


TEST_MODE = env.bool("DJANGO_TEST_MODE", default=True)
FRONTEND_URL = env("FRONTEND_URL", default=FRONTEND_URL)
APP_NAME = "RIINOX"
INVITATION_ACCEPT_PATH = "/accept-invite"
INVITATION_TTL_DAYS = 7
INVITATION_RESEND_COOLDOWN_SECONDS = 60



# see core/seeding/registry.py for details

SEED_ON_MIGRATE = True       # False: only `manage.py seed_defaults` seeds
SEEDING_SKIP = set()         # names of seeds to skip after migrate

# test settings: the template seed uploads files to Cloudinary
# SEEDING_SKIP = {"document_templates"}

BILLING_GRACE_PERIOD_DAYS = 7
BILLING_RENEWAL_LEEWAY_HOURS = 24

# ------------------------------------------------------------------------------
# Billing providers (core.applications.subscriptions.providers)
# ------------------------------------------------------------------------------
# Which provider charges each currency; "*" is the fallback.
BILLING_PROVIDER_BY_CURRENCY = env.dict(
    "BILLING_PROVIDER_BY_CURRENCY", default={"NGN": "paystack", "*": "paystack"}
)
# Hosts the frontend may ask the provider to redirect back to after checkout.
# Anything else is refused (INVALID_CALLBACK_URL), so checkout can't be turned
# into an open redirect.
BILLING_ALLOWED_CALLBACK_HOSTS = env.list("BILLING_ALLOWED_CALLBACK_HOSTS", default=[])
PAYSTACK_SECRET_KEY = env("PAYSTACK_SECRET_KEY", default="")
# True: a verified webhook is settled right after the request commits. False:
# only the `billing.process_webhook_backlog` task settles it (higher throughput).
BILLING_WEBHOOK_PROCESS_INLINE = env.bool("BILLING_WEBHOOK_PROCESS_INLINE", default=True)
# Optional second check on webhooks, after the HMAC signature: only accept them from
# these source IPs (Paystack publishes theirs: 52.31.139.75, 52.49.173.169,
# 52.214.14.220). Empty = off. The client IP is read through REST_FRAMEWORK
# NUM_PROXIES, so set that to the number of proxies in front of the app first.
BILLING_WEBHOOK_ALLOWED_IPS = env.list("BILLING_WEBHOOK_ALLOWED_IPS", default=[])
# Who gets "money moved but the books don't add up" alerts (refunds needed).
# Empty = the site ADMINS.
BILLING_ALERT_EMAILS = env.list("BILLING_ALERT_EMAILS", default=[])

# ------------------------------------------------------------------------------
# Billing background jobs (core.applications.subscriptions.tasks). Synced into
# django-celery-beat's database schedule when beat starts. Every job works in
# bounded batches and takes a lock, so overlapping runs can't double-charge.
# ------------------------------------------------------------------------------
CELERY_BEAT_SCHEDULE = {
    "billing-renewals": {"task": "billing.run_renewals", "schedule": 15 * 60},
    "billing-period-ends": {"task": "billing.run_period_ends", "schedule": 15 * 60},
    "billing-expirations": {"task": "billing.run_expirations", "schedule": 15 * 60},
    "billing-reconciliation": {"task": "billing.run_reconciliation", "schedule": 30 * 60},
    "billing-usage-recount": {"task": "billing.reconcile_transaction_usage", "schedule": 60 * 60},
    "billing-webhook-backlog": {"task": "billing.process_webhook_backlog", "schedule": 5 * 60},
    # Daily alerts are deduplicated per branch per day, so running every 6 hours only
    # makes sure no organization's morning is missed across timezones.
    "notifications-expiring-batches": {"task": "notifications.scan_expiring_batches", "schedule": 6 * 60 * 60},
    "notifications-overdue-invoices": {"task": "notifications.scan_overdue_invoices", "schedule": 6 * 60 * 60},
    "sales-expire-idle-carts": {"task": "sales.expire_idle_carts", "schedule": 6 * 60 * 60},
    # Automatic payment reminders (only organisations that switched them on). Each invoice is
    # reminded at most once per its organisation's interval, so the 6-hour cadence is safe.
    "invoices-automatic-reminders": {"task": "invoices.send_automatic_reminders", "schedule": 6 * 60 * 60},
    "retention-read-notifications": {"task": "notifications.purge_read_notifications", "schedule": 24 * 60 * 60},
    "retention-audit-logs": {"task": "notifications.purge_expired_audit_logs", "schedule": 24 * 60 * 60},
    # Search by photo: index any product photo whose upload job failed for good.
    "products-index-missing-images": {"task": "products.index_missing_images", "schedule": 60 * 60},
    "products-resume-import-images": {"task": "products.resume_import_images", "schedule": 10 * 60},
}

# Point-of-sale carts: open carts idle this long are abandoned; abandoned carts are
# deleted this long afterwards. Nothing is reserved, so expiring a cart frees nothing.
CART_EXPIRY_DAYS = env.int("CART_EXPIRY_DAYS", default=7)
CART_PURGE_DAYS = env.int("CART_PURGE_DAYS", default=30)

# Dashboard: aggregate sections are cached briefly per organization/branch/period/permission.
DASHBOARD_CACHE_SECONDS = env.int("DASHBOARD_CACHE_SECONDS", default=60)

# Channels (live notifications over WebSockets). Redis carries pushes between server
# processes, so a notification created on one worker reaches a socket held by another.
ASGI_APPLICATION = "config.asgi.application"
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [REDIS_URL], "capacity": 1500, "expiry": 30},
    },
}

# Notification emails: "thread" = sent from the web process (no Celery worker needed),
# "celery" = queued to a worker (retries), "sync" = inline. See notification/mailer.py.
# Follows BACKGROUND_WORKER_ENABLED; only set NOTIFICATION_EMAIL_MODE yourself to override it.
# Retention (core/applications/notification/retention.py): read notifications 90 days after
# reading; audit entries 7 years. Financial records follow their own rules and aren't touched.
NOTIFICATION_READ_RETENTION_DAYS = env.int("NOTIFICATION_READ_RETENTION_DAYS", default=90)
AUDIT_LOG_RETENTION_YEARS = env.int("AUDIT_LOG_RETENTION_YEARS", default=7)
NOTIFICATION_EMAIL_MODE = env(
    "NOTIFICATION_EMAIL_MODE", default="celery" if BACKGROUND_WORKER_ENABLED else "thread"
)

# ------------------------------------------------------------------------------
# Search by photo (core.applications.products.image_search): an open-source model
# (MobileNetV2, ONNX) run on our own CPUs. Downloaded and checksum-verified on first use,
# or at deploy with `manage.py fetch_image_model`. Vectors live in PostgreSQL (pgvector).
# ------------------------------------------------------------------------------
IMAGE_SEARCH_MODEL_PATH = env("IMAGE_SEARCH_MODEL_PATH", default=str(BASE_DIR / "var" / "models" / "mobilenetv2-12.onnx"))
IMAGE_SEARCH_EMBEDDER = "core.applications.products.image_search.OnnxEmbedder"
# Index each new product photo in the background right after upload.
IMAGE_SEARCH_AUTO_INDEX = env.bool("IMAGE_SEARCH_AUTO_INDEX", default=True)
# CPU threads per model run. 1 suits many concurrent requests; raise for a dedicated worker.
IMAGE_SEARCH_THREADS = env.int("IMAGE_SEARCH_THREADS", default=1)

# ------------------------------------------------------------------------------
# Product import (core.applications.products.importer / import_images)
# Without a worker the file is imported inside the request, so files stay small; with
# BACKGROUND_WORKER_ENABLED the worker takes bigger files.
# ------------------------------------------------------------------------------
PRODUCT_IMPORT_MAX_ROWS_INLINE = env.int("PRODUCT_IMPORT_MAX_ROWS_INLINE", default=500)
PRODUCT_IMPORT_MAX_ROWS_BACKGROUND = env.int("PRODUCT_IMPORT_MAX_ROWS_BACKGROUND", default=5000)
PRODUCT_IMPORT_MAX_FILE_MB = env.int("PRODUCT_IMPORT_MAX_FILE_MB", default=5)
# Photos from links in the sheet (e.g. Google Form uploads in Google Drive).
PRODUCT_IMPORT_IMAGE_MAX_MB = env.int("PRODUCT_IMPORT_IMAGE_MAX_MB", default=5)
PRODUCT_IMPORT_IMAGE_TIMEOUT_SECONDS = env.int("PRODUCT_IMPORT_IMAGE_TIMEOUT_SECONDS", default=15)
PRODUCT_IMPORT_IMAGE_MAX_ATTEMPTS = env.int("PRODUCT_IMPORT_IMAGE_MAX_ATTEMPTS", default=3)
# Without a worker: how many photos one "process images" call fetches, and its time budget,
# so a call always ends well inside the web server's timeout.
PRODUCT_IMPORT_IMAGE_BATCH_SIZE = env.int("PRODUCT_IMPORT_IMAGE_BATCH_SIZE", default=10)
PRODUCT_IMPORT_IMAGE_BATCH_SECONDS = env.int("PRODUCT_IMPORT_IMAGE_BATCH_SECONDS", default=20)
# Optional allow-list of photo hosts (e.g. "drive.google.com,res.cloudinary.com"). Empty: any
# public https host. Private and internal addresses are always refused.
PRODUCT_IMPORT_IMAGE_ALLOWED_HOSTS = env.list("PRODUCT_IMPORT_IMAGE_ALLOWED_HOSTS", default=[])
