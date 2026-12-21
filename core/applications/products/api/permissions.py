from __future__ import annotations

from core.applications.users.permissions import BaseTenantPermission
from core.helper.enums import PermissionCode


class ProductPermission(BaseTenantPermission):
    """
    Action-level and object-level permission enforcement for Product and Variant endpoints.
    Enforces tenant isolation and granular capabilities:
      - list: VIEW_PRODUCTS
      - retrieve: VIEW_PRODUCTS
      - create: CREATE_PRODUCT
      - update / partial_update: EDIT_PRODUCT
      - destroy / archive: ARCHIVE_PRODUCT (PRD §44)
      - restore: EDIT_PRODUCT (PRD §44)
    """

    action_permissions: dict[str, str] = {
        "list": PermissionCode.VIEW_PRODUCTS,
        "retrieve": PermissionCode.VIEW_PRODUCTS,
        "summary": PermissionCode.VIEW_PRODUCTS,
        "search_by_image": PermissionCode.VIEW_PRODUCTS,
        "create": PermissionCode.CREATE_PRODUCT,
        "import_products": PermissionCode.CREATE_PRODUCT,
        "import_template": PermissionCode.CREATE_PRODUCT,
        "update": PermissionCode.EDIT_PRODUCT,
        "partial_update": PermissionCode.EDIT_PRODUCT,
        "destroy": PermissionCode.ARCHIVE_PRODUCT,
        "archive": PermissionCode.ARCHIVE_PRODUCT,
        "restore": PermissionCode.EDIT_PRODUCT,
        "stock": PermissionCode.VIEW_INVENTORY,
        "place_stock": PermissionCode.TRANSFER_STOCK,
        "correct_batch": PermissionCode.EDIT_PRODUCT,
    }
    default_permission: str = PermissionCode.VIEW_PRODUCTS


class CategoryPermission(BaseTenantPermission):
    """
    Action-level and object-level permission enforcement for Category endpoints.
    Enforces tenant isolation and granular capabilities:
      - list / retrieve: VIEW_PRODUCTS
      - create / update / partial_update / destroy: MANAGE_CATEGORIES
    """

    action_permissions: dict[str, str] = {
        "list": PermissionCode.VIEW_PRODUCTS,
        "retrieve": PermissionCode.VIEW_PRODUCTS,
        "create": PermissionCode.MANAGE_CATEGORIES,
        "update": PermissionCode.MANAGE_CATEGORIES,
        "partial_update": PermissionCode.MANAGE_CATEGORIES,
        "destroy": PermissionCode.MANAGE_CATEGORIES,
    }
    default_permission: str = PermissionCode.VIEW_PRODUCTS


class BrandPermission(BaseTenantPermission):
    """
    Action-level and object-level permission enforcement for Brand endpoints.
    Enforces tenant isolation and granular capabilities:
      - list / retrieve: VIEW_PRODUCTS
      - create / update / partial_update / destroy: MANAGE_CATEGORIES
    """

    action_permissions: dict[str, str] = {
        "list": PermissionCode.VIEW_PRODUCTS,
        "retrieve": PermissionCode.VIEW_PRODUCTS,
        "create": PermissionCode.MANAGE_CATEGORIES,
        "update": PermissionCode.MANAGE_CATEGORIES,
        "partial_update": PermissionCode.MANAGE_CATEGORIES,
        "destroy": PermissionCode.MANAGE_CATEGORIES,
    }
    default_permission: str = PermissionCode.VIEW_PRODUCTS





class ProductImagePermission(BaseTenantPermission):
    """
    /products/{product_id}/images/:
      - list / retrieve: VIEW_PRODUCTS
      - create (upload) / partial_update / destroy: EDIT_PRODUCT
    """

    action_permissions: dict[str, str] = {
        "list": PermissionCode.VIEW_PRODUCTS,
        "retrieve": PermissionCode.VIEW_PRODUCTS,
        "create": PermissionCode.EDIT_PRODUCT,
        "partial_update": PermissionCode.EDIT_PRODUCT,
        "destroy": PermissionCode.EDIT_PRODUCT,
    }
    default_permission: str = PermissionCode.EDIT_PRODUCT


class AttributePermission(BaseTenantPermission):
    """Variant attributes are catalogue structure, like categories: view with VIEW_PRODUCTS, edit with MANAGE_CATEGORIES."""

    action_permissions: dict[str, str] = {
        "list": PermissionCode.VIEW_PRODUCTS,
        "retrieve": PermissionCode.VIEW_PRODUCTS,
    }
    default_permission: str = PermissionCode.MANAGE_CATEGORIES


class ProductImportPermission(BaseTenantPermission):
    """Import history, photo fetching and retries: all need CREATE_PRODUCT."""

    default_permission: str = PermissionCode.CREATE_PRODUCT
