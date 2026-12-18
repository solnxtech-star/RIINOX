from __future__ import annotations

from core.applications.users.permissions import BaseTenantPermission
from core.helper.enums import PermissionCode


class ApprovalRequestPermission(BaseTenantPermission):
    """
    Any member may list (they see only their own requests unless they can decide or hold
    VIEW_APPROVALS), ask, and withdraw their own. Who may approve or reject is decided per
    request in the service (Owner; the rule's roles or APPROVE_REQUESTS; their branch; not their own).
    """

    action_permissions: dict[str, str] = {}
    default_permission = None


class ApprovalRulePermission(BaseTenantPermission):
    action_permissions: dict[str, str] = {
        "list": PermissionCode.VIEW_SETTINGS,
        "update": PermissionCode.EDIT_SETTINGS,
    }
    default_permission = PermissionCode.EDIT_SETTINGS
