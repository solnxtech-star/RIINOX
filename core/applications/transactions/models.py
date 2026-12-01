import auto_prefetch
from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.helper.enums import AccountNameChoices
from core.helper.enums import TransactionStatusChoices
from core.helper.enums import TransactionTypeChoices
from core.helper.models import TimeBasedModel
from core.applications.transactions.queryset import (
    TransactionQuerySet,
    FinancialLedgerEntryQuerySet,
)


class Transaction(TimeBasedModel):
    """
    The unified business event model. This represents a single atomic
    operation (like a Sale, a Purchase, or a Stock Adjustment).
    It acts as the parent object for both Financial and Inventory effects.
    """
    objects = TransactionQuerySet.as_manager()
    # Unique within the organization (constraint below). It used to be unique across ALL
    # organizations, but some ids come from per-organization numbers (INV-000001), so the second
    # organization to confirm its invoice INV-000001 hit a database error.
    transaction_id = models.CharField(
        _("Transaction ID"),
        max_length=50,
        help_text=_("Human-readable identifier, unique within the organization (e.g., SALE-7K2Q9M3A)."),
    )
    organization = auto_prefetch.ForeignKey(
        "users.Organization",
        on_delete=models.CASCADE,
        related_name="transactions",
    )
    transaction_type = models.CharField(
        max_length=30,
        choices=TransactionTypeChoices.choices,
        db_index=True,
    )
    status = models.CharField(
        max_length=20,
        choices=TransactionStatusChoices.choices,
        default=TransactionStatusChoices.PENDING,
        db_index=True,
    )

    # Generic relation to the originating document (Invoice, Payment, Adjustment)
    content_type = models.ForeignKey(ContentType, on_delete=models.SET_NULL, null=True, blank=True)
    object_id = models.CharField(max_length=255, null=True, blank=True)
    reference = GenericForeignKey("content_type", "object_id")

    created_by = auto_prefetch.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_transactions",
    )
    # The location the event happened at (PRD §35), so transactions can be limited
    # to a member's locations. A transfer records its source location. NULL only
    # for organization-level events with no location.
    location = auto_prefetch.ForeignKey(
        "warehouse.Warehouse",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="transactions",
    )
    notes = models.TextField(blank=True, null=True)

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Transaction")
        verbose_name_plural = _("Transactions")
        ordering = ["-created_at"]
        indexes = [
            # The transaction list: one organization, newest first.
            models.Index(fields=["organization", "-created_at"], name="trx_org_created_idx"),
            # "Which transaction did this invoice / purchase / adjustment create?" (voids, the
            # purchase stock-activity tab): without it, each lookup scans the organization's history.
            models.Index(fields=["content_type", "object_id"], name="trx_ref_idx"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["organization", "transaction_id"], name="trx_org_txid_uniq"),
        ]

    def __str__(self):
        return f"{self.transaction_id} ({self.get_transaction_type_display()})"


class FinancialLedgerEntry(TimeBasedModel):
    """
    The financial effect of a Transaction, adhering to Double-Entry accounting.
    Every Transaction must have a set of Ledger Entries where total Debits = total Credits.
    """
    objects = FinancialLedgerEntryQuerySet.as_manager()
    transaction = auto_prefetch.ForeignKey(
        Transaction,
        on_delete=models.CASCADE,
        related_name="financial_entries",
    )
    account_name = models.CharField(
        max_length=50,
        choices=AccountNameChoices.choices,
        db_index=True,
    )
    debit = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=0,
        help_text=_("Amount debited to the account. Increases Assets/Expenses, decreases Liabilities/Revenue/Equity.")
    )
    credit = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=0,
        help_text=_("Amount credited to the account. Increases Liabilities/Revenue/Equity, decreases Assets/Expenses.")
    )

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Financial Ledger Entry")
        verbose_name_plural = _("Financial Ledger Entries")

    def __str__(self):
        return f"{self.transaction.transaction_id} - {self.get_account_name_display()}: Dr {self.debit} | Cr {self.credit}"
