class AuditAction:
    """Dotted `domain.event` codes. Each app adds its own here."""
    ORGANIZATION_CREATED = "organization.created"
    ORGANIZATION_UPDATED = "organization.updated"
    ORGANIZATION_DEACTIVATED = "organization.deactivated"
    ORGANIZATION_DELETED = "organization.deleted"
    # Sign-ins: one event per organization the user is an active member of (login isn't
    # tied to one organization). Failed sign-ins are only recorded for real accounts.
    AUTH_LOGIN = "auth.login"
    AUTH_LOGIN_FAILED = "auth.login_failed"
    AUTH_LOGOUT = "auth.logout"
    AUTH_GOOGLE_SIGNUP = "auth.google_signup"
    AUTH_GOOGLE_LINKED = "auth.google_linked"
    INVITATION_CREATED = "invitation.created"
    INVITATION_RESENT = "invitation.resent"
    INVITATION_REVOKED = "invitation.revoked"
    INVITATION_ACCEPTED = "invitation.accepted"
    MEMBERSHIP_ROLE_CHANGED = "membership.role_changed"
    MEMBERSHIP_DEACTIVATED = "membership.deactivated"
    MEMBERSHIP_REACTIVATED = "membership.reactivated"
    MEMBERSHIP_LOCATIONS_CHANGED = "membership.locations_changed"
    ROLE_PERMISSIONS_CHANGED = "role.permissions_changed"
    ROLE_CREATED = "role.created"
    ROLE_UPDATED = "role.updated"
    ROLE_DELETED = "role.deleted"
    INVOICE_VOIDED = "invoice.voided"
    INVOICE_CONFIRMED = "invoice.confirmed"
    INVOICE_CREATED = "invoice.created"
    INVOICE_UPDATED = "invoice.updated"
    INVOICE_ARCHIVED = "invoice.archived"
    INVOICE_UNARCHIVED = "invoice.unarchived"
    INVOICE_PAYMENT_RECORDED = "invoice.payment_recorded"
    INVOICE_PAYMENT_REVERSED = "invoice.payment_reversed"
    INVOICE_CREDIT_NOTE_ISSUED = "invoice.credit_note_issued"
    INVOICE_EMAILED = "invoice.emailed"
    INVOICE_REMINDER_SENT = "invoice.reminder_sent"

    # Product Events
    PRODUCT_CREATED = "product.created"
    PRODUCT_BATCH_CORRECTED = "product.batch_corrected"
    INVENTORY_STOCK_PLACED = "inventory.stock_placed"
    PRODUCT_UPDATED = "product.updated"
    PRODUCT_ARCHIVED = "product.archived"
    PRODUCT_RESTORED = "product.restored"
    PRODUCTS_IMPORTED = "product.imported"  # one per import file

    # Inventory Events
    INVENTORY_ADJUSTED = "inventory.adjusted"
    INVENTORY_ADJUSTMENT_REJECTED = "inventory.adjustment_rejected"
    INVENTORY_OPENING_STOCK_SET = "inventory.opening_stock_set"

    # Purchase Events
    PURCHASE_ORDER_CREATED = "purchase_order.created"
    PURCHASE_ORDER_APPROVED = "purchase_order.approved"
    PURCHASE_ORDER_UPDATED = "purchase_order.updated"
    PURCHASE_ORDER_RECEIVED = "purchase_order.received"
    PURCHASE_ORDER_CANCELLED = "purchase_order.cancelled"
    PURCHASE_ORDER_DELETED = "purchase_order.deleted"
    PURCHASE_PAYMENT_RECORDED = "purchase_order.payment_recorded"
    PURCHASE_PAYMENT_REVERSED = "purchase_order.payment_reversed"
    PURCHASE_RETURN_CREATED = "purchase_return.created"
    PURCHASE_INVOICE_RECORDED = "purchase_invoice.recorded"
    PURCHASE_INVOICE_VOIDED = "purchase_invoice.voided"
    PURCHASE_ORDER_SENT = "purchase_order.sent"
    PURCHASE_ORDER_SUPPLIER_RESPONDED = "purchase_order.supplier_responded"

    # Approval Events
    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_APPROVED = "approval.approved"
    APPROVAL_REJECTED = "approval.rejected"
    APPROVAL_CANCELLED = "approval.cancelled"
    APPROVAL_RULE_UPDATED = "approval_rule.updated"

    # Business settings
    BUSINESS_SETTINGS_UPDATED = "organization.business_settings_updated"
    DOCUMENT_NUMBERING_UPDATED = "organization.numbering_updated"
    TAX_CATEGORY_CREATED = "tax_category.created"
    TAX_CATEGORY_UPDATED = "tax_category.updated"
    TAX_CATEGORY_DELETED = "tax_category.deleted"

    # Sales Events
    SALES_ORDER_CREATED = "sales_order.created"
    SALES_ORDER_FULFILLED = "sales_order.fulfilled"
    SALES_ORDER_CANCELLED = "sales_order.cancelled"
    SALES_RETURN_CREATED = "sales_return.created"
    SALES_RETURN_REQUESTED = "sales_return.requested"
    SALES_RETURN_APPROVED = "sales_return.approved"
    SALES_RETURN_REJECTED = "sales_return.rejected"
    SALES_RETURN_CANCELLED = "sales_return.cancelled"

    # Customer Events
    CUSTOMER_CREATED = "customer.created"
    CUSTOMER_UPDATED = "customer.updated"
    CUSTOMER_DEACTIVATED = "customer.deactivated"
    CUSTOMER_DELETED = "customer.deleted"
    CUSTOMER_CREDIT_ADJUSTED = "customer.credit_adjusted"

    # Expense Events
    EXPENSE_RECORDED = "expense.recorded"
    EXPENSE_UPDATED = "expense.updated"
    EXPENSE_VOIDED = "expense.voided"

    # Notification Events
    NOTIFICATION_SETTINGS_UPDATED = "notification_settings.updated"
    AUDIT_LOG_RETENTION_PURGED = "audit_log.retention_purged"  # the 7-year purge records itself
    AUDIT_LOG_EXPORTED = "audit_log.exported"  # who took a copy of the log, with which filters

    # Location Events
    LOCATION_CREATED = "location.created"
    LOCATION_DEFAULT_CHANGED = "location.default_changed"
