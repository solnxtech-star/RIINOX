from django.db.models import TextChoices
from django.utils.translation import gettext_lazy as _


class UsersRole(TextChoices):
    """Defines roles available within an organization."""

    OWNER = "owner", _("Owner")   # Primary admin, usually the org creator
    ADMIN = "admin", _("Admin")   # Can manage org settings & members
    MEMBER = "member", _("Member")  # Regular team member with limited access


class InvoiceStatusChoices(TextChoices):
    """Represents the lifecycle status of an invoice."""

    PENDING = "pending", _("Pending")
    PAID = "paid", _("Paid")
    OVERDUE = "overdue", _("Overdue")
    CANCELLED = "cancelled", _("Cancelled")
    SENT = "sent", _("Sent")
    DRAFT = "draft", _("Draft")
    CONFIRMED = "confirmed", _("Confirmed")
    PARTIALLY_PAID = "partially_paid", _("Partially Paid")


class NotificationTypeChoices(TextChoices):
    """
    Types of notifications that can be sent to users.
    """

    INVOICE_ISSUED = "invoice_issued", _("Invoice Issued")
    INVOICE_DUE = "invoice_due", _("Invoice Due")
    PAYMENT_CONFIRMATION = "payment_confirmation", _("Payment Confirmation")
    LOW_STOCK = "low_stock", _("Low Stock")
    OUT_OF_STOCK = "out_of_stock", _("Out of Stock")
    STOCK_VARIANCE = "stock_variance", _("Stock Variance")
    LARGE_ADJUSTMENT = "large_adjustment", _("Large Adjustment")
    INVOICE_CANCELLED = "invoice_cancelled", _("Invoice Cancelled")
    RECEIPT_CANCELLED = "receipt_cancelled", _("Receipt Cancelled")
    SUSPICIOUS_ACTIVITY = "suspicious_activity", _("Suspicious Activity")
    LARGE_CUSTOMER_DEBT = "large_customer_debt", _("Large Customer Debt")
    PENDING_APPROVAL = "pending_approval", _("Pending Approval")
    FAILED_LOGIN = "failed_login", _("Failed Login")
    SALE_COMPLETED = "sale_completed", _("Sale Completed")
    PRODUCT_AVAILABLE = "product_available", _("Product Available")

class LocationType(TextChoices):
    BRANCH = "branch", _("Branch")
    STORE = "store", _("Store / Shop")
    WAREHOUSE = "warehouse", _("Warehouse")
    OFFICE = "office", _("Office")
    OTHER = "other", _("Other")


class NotificationStatusChoices(TextChoices):
    """Tracks the delivery status of a notification."""

    PENDING = "pending", _("Pending")
    SENT = "sent", _("Sent")
    FAILED = "failed", _("Failed")


class ReportTypeChoice(TextChoices):
    """Defines the available categories of system reports."""

    # Financial
    FINANCIAL_SUMMARY = "financial_summary", _("Financial Summary")
    TRANSACTION_HISTORY = "transaction_history", _("Transaction History")
    REVENUE = "revenue", _("Revenue Report")
    OUTSTANDING = "outstanding", _("Outstanding Payments")
    CLIENT = "client", _("Client Invoice Summary")

    # Inventory
    INVENTORY_SUMMARY = "inventory_summary", _("Inventory Summary")
    STOCK_LEVELS = "stock_levels", _("Stock Levels")
    STOCK_MOVEMENTS = "stock_movements", _("Stock Movements")

    # Sales
    SALES_SUMMARY = "sales_summary", _("Sales Summary")
    TOP_PRODUCTS = "top_products", _("Top Products")
    CUSTOMER_PURCHASES = "customer_purchases", _("Customer Purchases")

    # Compliance & audit
    AUDIT_LOG = "audit_log", _("Audit Log Report")
    USER_ACTIVITY = "user_activity", _("User Activity Report")
    SECURITY_EVENTS = "security_events", _("Security Events")

    # Custom
    CUSTOM = "custom", _("Custom Report")

class ProductTypeChoices(TextChoices):
    """
    Represents the type of a product.
    """
    PHYSICAL = "physical", _("Physical")
    SERVICE = "service", _("Service")
    DIGITAL = "digital", _("Digital")
    BUNDLE = "bundle", _("Bundle")
    CONSUMABLE = "consumable", _("Consumable")
    NON_STOCK = "non_stock", _("Non-Stock")


class TaxConfigChoices(TextChoices):
    """
    Represents the tax configuration for a product.
    """
    TAXABLE = "taxable", _("Taxable")
    NON_TAXABLE = "non_taxable", _("Non-Taxable")
    EXEMPT = "exempt", _("Exempt")


class ProductStatusChoices(TextChoices):
    """
    Represents the lifecycle status of a product in the inventory.
    """
    ACTIVE = "active", _("Active")
    INACTIVE = "inactive", _("Inactive")
    DISCONTINUED = "discontinued", _("Discontinued")
    ARCHIVED = "archived", _("Archived")

class UnitOfMeasureChoices(TextChoices):
    """
    Represents the unit of measure for products in the inventory.
    This can be used for stock tracking, sales, and reporting.

    The list is closed: users pick from it and can't add their own. Values are
    stored (max 10 characters), so never rename one; add new units instead.
    Each unit's kind lives in core.applications.products.units.UNIT_KINDS.
    """
    # Count
    PIECE = "pcs", _("Piece(s)")
    PAIR = "pair", _("Pair")
    SET = "set", _("Set")
    DOZEN = "dozen", _("Dozen")
    # Weight
    MILLIGRAM = "mg", _("Milligram")
    GRAM = "g", _("Gram")
    KILOGRAM = "kg", _("Kilogram")
    TONNE = "tonne", _("Tonne")
    OUNCE = "oz", _("Ounce")
    POUND = "lb", _("Pound")
    # Volume
    MILLILITRE = "ml", _("Millilitre")
    CENTILITRE = "cl", _("Centilitre")
    LITRE = "l", _("Litre")
    GALLON = "gal", _("Gallon")
    CUBIC_METRE = "m3", _("Cubic metre")
    # Length
    MILLIMETRE = "mm", _("Millimetre")
    CENTIMETRE = "cm", _("Centimetre")
    METRE = "m", _("Metre")
    INCH = "in", _("Inch")
    FOOT = "ft", _("Foot")
    YARD = "yd", _("Yard")
    # Area
    SQUARE_METRE = "sqm", _("Square metre")
    SQUARE_FOOT = "sqft", _("Square foot")
    # Time (services)
    HOUR = "hr", _("Hour")
    DAY = "day", _("Day")
    WEEK = "week", _("Week")
    MONTH = "month", _("Month")
    SESSION = "session", _("Session")
    # Packaging
    BOX = "box", _("Box")
    PACK = "pack", _("Pack")
    CARTON = "carton", _("Carton")
    CASE = "case", _("Case")
    CRATE = "crate", _("Crate")
    BAG = "bag", _("Bag")
    SACK = "sack", _("Sack")
    BOTTLE = "bottle", _("Bottle")
    CAN = "can", _("Can")
    TIN = "tin", _("Tin")
    JAR = "jar", _("Jar")
    SACHET = "sachet", _("Sachet")
    TUBE = "tube", _("Tube")
    ROLL = "roll", _("Roll")
    SHEET = "sheet", _("Sheet")
    BUNDLE = "bundle", _("Bundle")
    BALE = "bale", _("Bale")
    TRAY = "tray", _("Tray")
    BUCKET = "bucket", _("Bucket")
    JERRYCAN = "jerrycan", _("Jerrycan")
    DRUM = "drum", _("Drum")
    KEG = "keg", _("Keg")
    PALLET = "pallet", _("Pallet")
    PLATE = "plate", _("Plate")
    # Local market measures
    MUDU = "mudu", _("Mudu")
    DERICA = "derica", _("Derica")
    PAINT = "paint", _("Paint (bucket)")
    CONGO = "congo", _("Congo")
    TRIP = "trip", _("Trip (truck load)")
    # Retired: kept only so older products that use it still load. Not offered
    # in the unit picker and refused on new products (see units.RETIRED_UNITS).
    OTHER = "other", _("Other")

class BulkDiscountTypeChoices(TextChoices):
    """How a bulk discount rule's amount is taken off a qualifying line."""
    PER_UNIT = "per_unit", _("Amount off each unit")
    LINE_TOTAL = "line_total", _("Amount off the line total")
    PERCENT = "percent", _("Percentage off")


class VendorStatusChoices(TextChoices):
    """
    Represents the lifecycle status of a vendor/supplier in the system.
    """
    ACTIVE = "active", _("Active")
    INACTIVE = "inactive", _("Inactive")

class PurchaseStatusChoices(TextChoices):
    """
    Represents the lifecycle status of a purchase order or procurement transaction.
    """
    DRAFT = "draft", _("Draft")
    ORDERED = "ordered", _("Ordered")
    PARTIALLY_RECEIVED = "partially_received", _("Partially Received")
    RECEIVED = "received", _("Received")
    CANCELLED = "cancelled", _("Cancelled")


class InventoryTransactionTypeChoices(TextChoices):
    """
    Represents the types of inventory transactions that can occur in the system.
    """
    PURCHASE_RECEIPT = "purchase_receipt", _("Purchase Receipt")
    SALE = "sale", _("Sale")
    ADJUSTMENT_IN = "adjustment_in", _("Adjustment (In)")
    ADJUSTMENT_OUT = "adjustment_out", _("Adjustment (Out)")
    TRANSFER_IN = "transfer_in", _("Transfer In")
    TRANSFER_OUT = "transfer_out", _("Transfer Out")
    RETURN = "return", _("Customer Return")
    DAMAGE = "damage", _("Damaged / Written Off")
    COUNT_CORRECTION = "count_correction", _("Physical Count Correction")


class ApprovalStatusChoices(TextChoices):
    """
    Represents the approval status of a document or transaction that requires managerial
    or administrative review.
    """

    NOT_REQUIRED = "not_required", _("Not Required")
    PENDING = "pending", _("Pending Approval")
    APPROVED = "approved", _("Approved")
    REJECTED = "rejected", _("Rejected")


class VarianceReasonChoices(TextChoices):
    """
    Represents the reasons for inventory variances or discrepancies that may arise during
    stock counts, audits, or reconciliations.
    """
    DAMAGED = "damaged", _("Damaged")
    MISSING = "missing", _("Missing")
    WRONG_ENTRY = "wrong_entry", _("Wrong Entry")
    UNRECORDED_RETURN = "unrecorded_return", _("Unrecorded Return")
    WAREHOUSE_ERROR = "warehouse_error", _("Warehouse Error")
    OTHER = "other", _("Other")

class CustomerTypeChoices(TextChoices):
    INDIVIDUAL = "individual", _("Individual")
    BUSINESS = "business", _("Business")


class CustomerStatusChoices(TextChoices):
    ACTIVE = "active", _("Active")
    INACTIVE = "inactive", _("Inactive")
    BLOCKED = "blocked", _("Blocked")


class PhysicalCountStatusChoices(TextChoices):
    DRAFT = "draft", _("Draft")
    COMPLETED = "completed", _("Completed")


class ActionChoice(TextChoices):
    """Generic CRUD and authentication actions."""

    CREATE = "create", _("Create")
    UPDATE = "update", _("Update")
    DELETE = "delete", _("Delete")
    LOGIN = "login", _("Login")
    LOGOUT = "logout", _("Logout")


class PaymentMethod(TextChoices):
    """
    How a customer or supplier was paid (PRD §26: cash, bank transfer, POS, card,
    online payment). Gateway names (stripe, paystack, nowpayments) stay valid for
    records that already use them; `online` covers any other online channel.
    """

    CASH = "cash", _("Cash")
    POS = "pos", _("POS Terminal")
    CARD = "card", _("Card")
    ONLINE = "online", _("Online Payment")
    STRIPE = "stripe", _("Stripe")
    PAYSTACK = "paystack", _("Paystack")
    NOWPAYMENTS = "nowpayments", _("NowPayments")
    BANK_TRANSFER = "bank_transfer", _("Bank Transfer")
    WALLET = "wallet", _("Wallet / Internal Credit")


class PaymentStatus(TextChoices):
    """Tracks the status of a payment transaction."""

    PENDING = "pending", _("Pending")
    SUCCESS = "success", _("Success")
    FAILED = "failed", _("Failed")
    REFUNDED = "refunded", _("Refunded")
    CANCELLED = "cancelled", _("Cancelled")


class AuditActionChoices(TextChoices):
    """Tracks audit-related system actions."""

    CREATE = "create", _("Create")
    UPDATE = "update", _("Update")
    DELETE = "delete", _("Delete")
    LOGIN = "login", _("Login")
    LOGOUT = "logout", _("Logout")
    VOID = "void", _("Void")
    CONFIRM = "confirm", _("Confirm")
    APPROVE = "approve", _("Approve")
    REJECT = "reject", _("Reject")
    ADJUST = "adjust", _("Stock Adjustment")
    RECEIVE = "receive", _("Goods Received")
    COUNT = "count", _("Physical Count")


class ReportFormatChoices(TextChoices):
    """Supported formats for generated reports."""

    PDF = "pdf", _("PDF")
    CSV = "csv", _("CSV")
    XLSX = "xlsx", _("Excel")


class ReportStatusChoices(TextChoices):
    """Tracks the lifecycle of report generation."""

    PENDING = "pending", _("Pending")
    GENERATED = "generated", _("Generated")
    FAILED = "failed", _("Failed")


class OrganizationTypeChoices(TextChoices):
    SCHOOL = "school", _("School")
    BUSINESS = "business", _("Business")
    NGO = "ngo", _("Non-Profit / NGO")
    GOVERNMENT = "government", _("Government")
    OTHER = "other", _("Other")


class TEMPLATE_TYPES(TextChoices):
    INVOICE = "invoice", _("Invoice")
    RECEIPT = "receipt", _("Receipt")
    QUOTE = "quote", _("Quote")
    CREDIT_NOTE = "credit_note", _("Credit Note")


class TransactionTypeChoices(TextChoices):
    """Types of unified business events."""
    SALE = "sale", _("Sale")
    PURCHASE = "purchase", _("Purchase")
    PAYMENT_RECEIVED = "payment_received", _("Payment Received")
    PAYMENT_SENT = "payment_sent", _("Payment Sent")
    REFUND = "refund", _("Refund")
    STOCK_ADJUSTMENT = "stock_adjustment", _("Stock Adjustment")
    STOCK_TRANSFER = "stock_transfer", _("Stock Transfer")
    RETURN = "return", _("Customer Return")
    OPENING_STOCK = "opening_stock", _("Opening Stock")
    EXPENSE = "expense", _("Operating Expense")
    PAYMENT_REVERSED = "payment_reversed", _("Payment Reversed")


class TransactionStatusChoices(TextChoices):
    """Lifecycle status of a transaction."""
    PENDING = "pending", _("Pending")
    COMPLETED = "completed", _("Completed")
    REVERSED = "reversed", _("Reversed")
    FAILED = "failed", _("Failed")


class AccountNameChoices(TextChoices):
    """Hardcoded chart of accounts for simplified double-entry bookkeeping."""
    CASH_BANK = "cash_bank", _("Cash / Bank")
    ACCOUNTS_RECEIVABLE = "accounts_receivable", _("Accounts Receivable")
    ACCOUNTS_PAYABLE = "accounts_payable", _("Accounts Payable")
    SALES_REVENUE = "sales_revenue", _("Sales Revenue")
    COGS = "cogs", _("Cost of Goods Sold")
    INVENTORY_ASSET = "inventory_asset", _("Inventory Asset")
    DISCOUNTS = "discounts", _("Discounts Given")
    TAX_PAYABLE = "tax_payable", _("Tax Payable")
    OPERATING_EXPENSES = "operating_expenses", _("Operating Expenses")


class ExpenseCategory(TextChoices):
    """What an operating expense was spent on (Expenses module)."""

    RENT = "rent", _("Rent")
    UTILITIES = "utilities", _("Utilities (electricity, water, internet)")
    FUEL = "fuel", _("Fuel / Generator")
    SALARIES = "salaries", _("Salaries & Wages")
    TRANSPORT = "transport", _("Transport & Logistics")
    MAINTENANCE = "maintenance", _("Repairs & Maintenance")
    MARKETING = "marketing", _("Marketing & Advertising")
    SUPPLIES = "supplies", _("Office & Shop Supplies")
    TAXES_LEVIES = "taxes_levies", _("Taxes, Levies & Permits")
    BANK_CHARGES = "bank_charges", _("Bank & POS Charges")
    OTHER = "other", _("Other")


class ExpenseStatus(TextChoices):
    RECORDED = "recorded", _("Recorded")
    VOID = "void", _("Void")

class SubscriptionStatus(TextChoices):
    TRIALING = "trialing", _("Trialing")
    ACTIVE = "active", _("Active")
    PAST_DUE = "past_due", _("Past Due")
    CANCELED = "canceled", _("Canceled")
    EXPIRED = "expired", _("Expired")


class BillingInterval(TextChoices):
    MONTHLY = "monthly", _("Monthly")
    YEARLY = "yearly", _("Yearly")

class PaymentKind(TextChoices):
    CHECKOUT = "checkout", _("Checkout")
    RENEWAL = "renewal", _("Renewal")


class PaymentTransactionStatus(TextChoices):
    PENDING = "pending", _("Pending")
    SUCCESS = "success", _("Success")
    FAILED = "failed", _("Failed")
    ABANDONED = "abandoned", _("Abandoned")


class PaymentMethodStatus(TextChoices):
    ACTIVE = "active", _("Active")
    EXPIRED = "expired", _("Expired")
    REVOKED = "revoked", _("Revoked")


class WebhookEventStatus(TextChoices):
    RECEIVED = "received", _("Received")
    PROCESSED = "processed", _("Processed")
    IGNORED = "ignored", _("Ignored")
    FAILED = "failed", _("Failed")


class SubscriptionEventType(TextChoices):
    CREATED = "created", _("Created")
    ACTIVATED = "activated", _("Activated")
    RENEWED = "renewed", _("Renewed")
    RENEWAL_FAILED = "renewal_failed", _("Renewal failed")
    PAST_DUE = "past_due", _("Past due")
    PLAN_CHANGED = "plan_changed", _("Plan changed")
    CANCEL_REQUESTED = "cancel_requested", _("Cancel requested")
    CANCELED = "canceled", _("Canceled")
    EXPIRED = "expired", _("Expired")
    PAYMENT_METHOD_CHANGED = "payment_method_changed", _("Payment method changed")


class UsageMetric(TextChoices):
    USERS = "users", _("Users")
    PRODUCTS = "products", _("Products")
    LOCATIONS = "locations", _("Locations")
    TRANSACTIONS = "transactions", _("Transactions")
    STORAGE_MB = "storage_mb", _("Storage (MB)")

class CustomerType(TextChoices):
    INDIVIDUAL = "individual", _("Individual")
    BUSINESS = "business", _("Business")


class FeatureCode(TextChoices):
    API_ACCESS = "API_ACCESS", _("API access")
    CUSTOM_TEMPLATES = "CUSTOM_TEMPLATES", _("Custom document templates")
    CUSTOM_DOCUMENT_NUMBERING = "CUSTOM_DOCUMENT_NUMBERING", _("Custom document numbering")
    INTEGRATIONS = "INTEGRATIONS", _("Integrations")
    SMS_NOTIFICATIONS = "SMS_NOTIFICATIONS", _("SMS notifications")
    PRIORITY_SUPPORT = "PRIORITY_SUPPORT", _("Priority support")

class PaymentTransactionKind(TextChoices):
    CHECKOUT = "checkout", _("Checkout")   # customer-initiated; saves the payment method
    RENEWAL = "renewal", _("Renewal")
class BillingPaymentMethodStatus(TextChoices):
    ACTIVE = "active", _("Active")
    EXPIRED = "expired", _("Expired")
    REVOKED = "revoked", _("Revoked")
class CustomerStatus(TextChoices):
    ACTIVE = "active", _("Active")
    INACTIVE = "inactive", _("Inactive")
    BLOCKED = "blocked", _("Blocked")



class StaffSizeChoices(TextChoices):
    ONE_TO_FIVE = "1-5", _("1–5")
    SIX_TO_TEN = "6-10", _("6–10")
    ELEVEN_TO_FIFTY = "11-50", _("11–50")
    FIFTY_PLUS = "50+", _("50+")

class SalePaymentStatusChoices(TextChoices):
    UNPAID = "unpaid", _("Unpaid")
    PARTIALLY_PAID = "partially_paid", _("Partially Paid")
    PAID = "paid", _("Paid")
    REFUNDED = "refunded", _("Refunded")

class SaleFulfillmentStatusChoices(TextChoices):
    UNFULFILLED = "unfulfilled", _("Unfulfilled")
    PARTIALLY_FULFILLED = "partially_fulfilled", _("Partially Fulfilled")
    FULFILLED = "fulfilled", _("Fulfilled")
    CANCELED = "canceled", _("Canceled")
    RETURNED = "returned", _("Returned")


class SaleReturnStatusChoices(TextChoices):
    """A return waits for approval, or takes effect at once for someone who can approve."""
    PENDING = "pending", _("Pending approval")
    COMPLETED = "completed", _("Completed")
    REJECTED = "rejected", _("Rejected")
    CANCELLED = "cancelled", _("Cancelled")  # withdrawn by the person who asked, before a decision


class DiscountTypeChoices(TextChoices):
    PERCENTAGE = "percentage", _("Percentage")
    FIXED = "fixed", _("Fixed Amount")

class RefundMethodChoices(TextChoices):
    STORE_CREDIT = "store_credit", _("Store Credit")
    ORIGINAL_PAYMENT = "original_payment", _("Original Payment")
    CASH = "cash", _("Cash")

class ItemConditionChoices(TextChoices):
    NEW = "new", _("New")
    OPEN_BOX = "open_box", _("Open Box")
    DAMAGED = "damaged", _("Damaged")
    DEFECTIVE = "defective", _("Defective")

class RestockActionChoices(TextChoices):
    RETURN_TO_STOCK = "return_to_stock", _("Return to Stock")
    WRITE_OFF = "write_off", _("Write Off")
    QUARANTINE = "quarantine", _("Quarantine")


class InvitationStatus(TextChoices):
    PENDING = "pending", _("Pending")
    ACCEPTED = "accepted", _("Accepted")
    REVOKED = "revoked", _("Revoked")


class PermissionCode(TextChoices):
    # dashboard
    VIEW_DASHBOARD = "VIEW_DASHBOARD"
    VIEW_DASHBOARD_PROFIT = "VIEW_DASHBOARD_PROFIT"
    # products & categories
    VIEW_PRODUCTS = "VIEW_PRODUCTS"
    CREATE_PRODUCT = "CREATE_PRODUCT"
    EDIT_PRODUCT = "EDIT_PRODUCT"
    ARCHIVE_PRODUCT = "ARCHIVE_PRODUCT"
    EDIT_SELLING_PRICE = "EDIT_SELLING_PRICE"
    VIEW_PRODUCT_COSTS = "VIEW_PRODUCT_COSTS"
    EDIT_PRODUCT_COSTS = "EDIT_PRODUCT_COSTS"
    MANAGE_CATEGORIES = "MANAGE_CATEGORIES"
    # customers & suppliers
    VIEW_CUSTOMERS = "VIEW_CUSTOMERS"
    MANAGE_CUSTOMERS = "MANAGE_CUSTOMERS"
    MANAGE_CUSTOMER_CREDIT = "MANAGE_CUSTOMER_CREDIT"
    VIEW_SUPPLIERS = "VIEW_SUPPLIERS"
    MANAGE_SUPPLIERS = "MANAGE_SUPPLIERS"
    # purchases & inventory
    VIEW_PURCHASES = "VIEW_PURCHASES"
    CREATE_PURCHASE = "CREATE_PURCHASE"
    RECEIVE_GOODS = "RECEIVE_GOODS"
    VIEW_INVENTORY = "VIEW_INVENTORY"
    REQUEST_STOCK_ADJUSTMENT = "REQUEST_STOCK_ADJUSTMENT"
    APPROVE_STOCK_ADJUSTMENT = "APPROVE_STOCK_ADJUSTMENT"
    TRANSFER_STOCK = "TRANSFER_STOCK"
    # sales, invoices, receipts, payments
    VIEW_SALES = "VIEW_SALES"
    CREATE_SALE = "CREATE_SALE"
    APPLY_DISCOUNT = "APPLY_DISCOUNT"
    CREATE_SALE_RETURN = "CREATE_SALE_RETURN"
    VIEW_INVOICES = "VIEW_INVOICES"
    CONFIRM_INVOICE = "CONFIRM_INVOICE"
    CANCEL_INVOICE = "CANCEL_INVOICE"
    VIEW_RECEIPTS = "VIEW_RECEIPTS"
    CANCEL_RECEIPT = "CANCEL_RECEIPT"
    VIEW_PAYMENTS = "VIEW_PAYMENTS"
    RECORD_PAYMENT = "RECORD_PAYMENT"
    REVERSE_PAYMENT = "REVERSE_PAYMENT"  # customer and supplier payments; Owner + Administrator
    # expenses
    VIEW_EXPENSES = "VIEW_EXPENSES"
    RECORD_EXPENSE = "RECORD_EXPENSE"
    VOID_EXPENSE = "VOID_EXPENSE"
    # reports & approvals
    VIEW_SALES_REPORTS = "VIEW_SALES_REPORTS"
    VIEW_INVENTORY_REPORTS = "VIEW_INVENTORY_REPORTS"
    VIEW_FINANCIAL_REPORTS = "VIEW_FINANCIAL_REPORTS"
    VIEW_APPROVALS = "VIEW_APPROVALS"
    APPROVE_REQUESTS = "APPROVE_REQUESTS"
    # team & roles
    VIEW_TEAM = "VIEW_TEAM"
    INVITE_TEAM_MEMBER = "INVITE_TEAM_MEMBER"
    REVOKE_INVITATION = "REVOKE_INVITATION"
    EDIT_TEAM_MEMBER = "EDIT_TEAM_MEMBER"
    REMOVE_TEAM_MEMBER = "REMOVE_TEAM_MEMBER"
    VIEW_ROLES = "VIEW_ROLES"
    MANAGE_ROLES = "MANAGE_ROLES"
    # platform
    VIEW_AUDIT_LOGS = "VIEW_AUDIT_LOGS"
    VIEW_SETTINGS = "VIEW_SETTINGS"
    EDIT_SETTINGS = "EDIT_SETTINGS"
    MANAGE_DOCUMENT_TEMPLATES = "MANAGE_DOCUMENT_TEMPLATES"
    MANAGE_BILLING = "MANAGE_BILLING"
    MANAGE_LOCATIONS = "MANAGE_LOCATIONS"

class PaymentTransactionStatus(TextChoices):
    PENDING = "pending", _("Pending")
    SUCCESS = "success", _("Success")
    FAILED = "failed", _("Failed")
    ABANDONED = "abandoned", _("Abandoned")


class PurchasePaymentStatusChoices(TextChoices):
    """
    Represents the payment settlement status of a purchase order.
    """
    UNPAID = "unpaid", _("Unpaid")
    PARTIALLY_PAID = "partially_paid", _("Partially Paid")
    PAID = "paid", _("Paid")
    REFUNDED = "refunded", _("Refunded")


class InvoiceTypeChoices(TextChoices):
    """
    Represents the classification of an invoice document.
    """
    CUSTOMER_INVOICE = "customer_invoice", _("Customer Invoice")
    SUPPLIER_INVOICE = "supplier_invoice", _("Supplier Invoice")
