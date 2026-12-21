from __future__ import annotations

from typing import Any

from core.applications.users.permissions import BaseTenantPermission
from core.helper.enums import PermissionCode


class SettingsPermission(BaseTenantPermission):
    """Read: VIEW_SETTINGS. Change: EDIT_SETTINGS."""

    def get_required_permission(self, view: Any) -> str | None:
        method = getattr(getattr(view, "request", None), "method", "GET")
        return PermissionCode.VIEW_SETTINGS if method in ("GET", "HEAD", "OPTIONS") else PermissionCode.EDIT_SETTINGS


class TaxCategoryPermission(BaseTenantPermission):
    """Read: VIEW_PRODUCTS (the product form picks a category). Change: EDIT_SETTINGS."""

    def get_required_permission(self, view: Any) -> str | None:
        method = getattr(getattr(view, "request", None), "method", "GET")
        return PermissionCode.VIEW_PRODUCTS if method in ("GET", "HEAD", "OPTIONS") else PermissionCode.EDIT_SETTINGS
