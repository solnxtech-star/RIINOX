# core/applications/users/apps.py
from importlib.util import find_spec

from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class UsersConfig(AppConfig):
    name = "core.applications.users"
    verbose_name = _("Users")

    def ready(self):
        # Import signals only if the module exists, so a real ImportError inside
        # it is no longer swallowed (the old `suppress(ImportError)` hid those).
        if find_spec("core.applications.users.signals"):
            import core.applications.users.signals  # noqa: F401, PLC0415

        # A role or membership change mid-request must be seen by later permission checks in the
        # same request (core/helper/request_memo.py).
        from django.db.models.signals import post_delete
        from django.db.models.signals import post_save

        from core.applications.users.models import Membership
        from core.applications.users.models import Role
        from core.applications.users.models import RolePermission
        from core.helper.request_memo import clear

        def _forget(sender, **kwargs):
            clear()

        for model in (Membership, Role, RolePermission):
            post_save.connect(_forget, sender=model, weak=False, dispatch_uid=f"request_memo:save:{model.__name__}")
            post_delete.connect(_forget, sender=model, weak=False, dispatch_uid=f"request_memo:del:{model.__name__}")
