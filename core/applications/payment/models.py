import auto_prefetch
from django.conf import settings
from django.db import models
from django.db import transaction
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _

from core.helper.enums import PaymentMethod
from core.helper.enums import PaymentStatus
from core.helper.media import MediaHelper
from core.helper.models import TimeBasedModel


class Payment(TimeBasedModel):
    """
    Core record of a financial transaction made by a user.
    Links to invoices via InvoicePayment.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="payments",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=10, default="NGN")
    method = models.CharField(
        max_length=30,
        choices=PaymentMethod.choices,
        db_index=True,
    )
    status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.PENDING,
        db_index=True,
    )
    reference = models.CharField(
        _("Gateway Reference"),
        max_length=255,
        unique=True,
        help_text=_("Unique reference from the payment gateway"),
    )
    description = models.TextField(_("Description"), blank=True, null=True)

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Payment")
        verbose_name_plural = _("Payments")
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.method} {self.amount}{self.currency} ({self.status})"


class PaymentLog(TimeBasedModel):
    """
    Stores webhook events / gateway responses for audit.
    Keeps history of all notifications from external providers.
    """

    payment = models.ForeignKey(
        "Payment",
        on_delete=models.CASCADE,
        related_name="logs",
    )
    event = models.CharField(_("Event Type"), max_length=100)
    raw_data = models.JSONField(_("Raw Data"))
    processed = models.BooleanField(default=False)

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Payment Log")
        verbose_name_plural = _("Payment Logs")
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Log {self.event} for {self.payment.reference}"


class ReceiptSequenceCounter(TimeBasedModel):
    """
    Backs race-safe sequential receipt-number generation. One row per
    year; incremented under `select_for_update()` inside a transaction so
    two concurrent payments can never be assigned the same receipt number
    (the naive "query the max and add one" approach in the original model
    has exactly that race).
    """

    year = models.PositiveIntegerField(unique=True)
    last_sequence = models.PositiveIntegerField(default=0)

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Receipt Sequence Counter")
        verbose_name_plural = _("Receipt Sequence Counters")

    def __str__(self) -> str:
        return f"{self.year}: {self.last_sequence}"

    @classmethod
    def next_receipt_number(cls, year=None):
        """
        R-{year}-{n}, unique across the platform.

        PostgreSQL: `n` comes from a database sequence per year (payment_receipt_seq_{year}),
        which hands out numbers without locking anything, so payments from different shops
        never queue behind each other. Trade-off (approved): a payment that rolls back leaves
        a gap in the numbers; every completed payment still has its own unique number.
        Other databases (tests): the row-locked counter below.
        """
        from django.db import connection

        year = year or now().year
        if connection.vendor == "postgresql":
            return f"R-{year}-{str(cls._next_from_sequence(year)).zfill(4)}"
        with transaction.atomic():
            counter, _created = cls.objects.select_for_update().get_or_create(year=year)
            counter.last_sequence += 1
            counter.save(update_fields=["last_sequence"])
            return f"R-{year}-{str(counter.last_sequence).zfill(4)}"

    @classmethod
    def _next_from_sequence(cls, year: int) -> int:
        from django.db import DatabaseError
        from django.db import connection

        name = receipt_sequence_name(year)
        for _attempt in range(3):
            try:
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute("SELECT nextval(%s)", [name])
                    return cursor.fetchone()[0]
            except DatabaseError:
                # First payment of a new year: create the sequence, continuing from the old
                # counter if it was used this year. IF NOT EXISTS + retry handles two payments
                # creating it at the same moment.
                start = (cls.objects.filter(year=year).values_list("last_sequence", flat=True).first() or 0) + 1
                try:
                    with transaction.atomic(), connection.cursor() as cursor:
                        cursor.execute(f'CREATE SEQUENCE IF NOT EXISTS "{name}" START WITH {int(start)}')
                except DatabaseError:
                    pass
        raise RuntimeError(f"Could not allocate a receipt number from {name}.")


def receipt_sequence_name(year: int) -> str:
    return f"payment_receipt_seq_{int(year)}"


class InvoicePayment(TimeBasedModel):
    """
    Records a payment made towards an invoice. Functions as the Receipt
    entity from the PRD (§15, §23, §24) — sales_rep, balance_after, and
    the void trail are what the PRD requires that a bare payment record
    wouldn't capture; pdf_file backs the "generate as PDF / share by
    email or WhatsApp" requirement.
    """

    receipt_number = models.CharField(
        _("Receipt Number"),
        max_length=20,
        unique=True,
        editable=False,
        db_index=True,
    )
    invoice = auto_prefetch.ForeignKey(
        "invoice.Invoice",
        on_delete=models.CASCADE,
        related_name="payments",
    )
    payment = auto_prefetch.ForeignKey(
        "payment.Payment",
        on_delete=models.CASCADE,
        related_name="invoice_payments",
    )
    sales_rep = auto_prefetch.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="issued_receipts",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    balance_after = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        help_text=_("Remaining balance on the invoice immediately after this payment."),
    )
    tender_group = models.UUIDField(
        null=True,
        blank=True,
        db_index=True,
        editable=False,
        help_text=_(
            "Set when one payment was made with several methods at once (e.g. part cash, part transfer): "
            "every part is its own line with its own method, and they share this id."
        ),
    )
    pdf_file = models.FileField(
        upload_to=MediaHelper.get_image_upload_path,
        blank=True,
        null=True,
    )
    is_voided = models.BooleanField(default=False)
    voided_by = auto_prefetch.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="voided_receipts",
        limit_choices_to={"memberships__role__slug": "admin"},
    )
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=500, blank=True, default="", help_text=_("Why the payment was reversed."))
    received_on = models.DateTimeField(auto_now_add=True)

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Invoice Payment")
        verbose_name_plural = _("Invoice Payments")
        indexes = [
            # Payment report / dashboard: payments received in a date range (voided ones excluded).
            models.Index(fields=["received_on"], name="invpay_received_live_idx", condition=models.Q(is_voided=False)),
        ]

    def __str__(self) -> str:
        return f"Receipt for Invoice {self.invoice.invoice_number} - {self.amount}"

    def save(self, *args, **kwargs):
        if not self.receipt_number:
            self.receipt_number = ReceiptSequenceCounter.next_receipt_number()
        super().save(*args, **kwargs)


class Refund(TimeBasedModel):
    """
    Record of a refund against a payment. `approved_by` ties refunds into
    the same Admin-approval accountability trail as stock adjustments
    (PRD §32).
    """

    payment = models.ForeignKey(
        "Payment",
        on_delete=models.CASCADE,
        related_name="refunds",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.CharField(max_length=255, blank=True, null=True)
    reference = models.CharField(
        _("Refund Reference"),
        max_length=255,
        unique=True,
        help_text=_("Unique reference from the payment gateway"),
    )
    status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.PENDING,
    )
    approved_by = auto_prefetch.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_refunds",
        limit_choices_to={"memberships__role__slug": "admin"},
    )
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Refund")
        verbose_name_plural = _("Refunds")
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Refund {self.amount} for {self.payment.reference}"


class PurchasePayment(TimeBasedModel):
    """
    Records a payment made towards a purchase order (supplier payment).
    """

    receipt_number = models.CharField(
        _("Receipt Number"),
        max_length=20,
        unique=True,
        editable=False,
        db_index=True,
    )
    purchase = auto_prefetch.ForeignKey(
        "purchase.Purchase",
        on_delete=models.CASCADE,
        related_name="payments",
    )
    payment = auto_prefetch.ForeignKey(
        "payment.Payment",
        on_delete=models.CASCADE,
        related_name="purchase_payments",
    )
    recorded_by = auto_prefetch.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_purchase_payments",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    balance_after = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        help_text=_("Remaining balance on the purchase order immediately after this payment."),
    )
    payment_date = models.DateField(
        null=True,
        blank=True,
        help_text=_("Date the supplier payment was made (UI Page 15)."),
    )
    notes = models.TextField(
        blank=True,
        null=True,
        help_text=_("Additional notes or remarks for this supplier payment."),
    )
    supporting_document = models.FileField(
        upload_to=MediaHelper.get_image_upload_path,
        blank=True,
        null=True,
        help_text=_("Receipt or proof of payment from the supplier."),
    )
    # Size in bytes, recorded at upload (storage accounting reads this instead of asking the
    # file storage over the network). NULL for files uploaded before it existed.
    supporting_document_size = models.BigIntegerField(null=True, blank=True, editable=False)
    is_voided = models.BooleanField(default=False)
    voided_by = auto_prefetch.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="voided_purchase_payments",
        limit_choices_to={"memberships__role__slug": "admin"},
    )
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=500, blank=True, default="", help_text=_("Why the payment was reversed."))
    received_on = models.DateTimeField(auto_now_add=True)

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Purchase Payment")
        verbose_name_plural = _("Purchase Payments")
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Payment for Purchase {self.purchase.purchase_number} - {self.amount}"

    def save(self, *args, **kwargs):
        if not self.receipt_number:
            self.receipt_number = ReceiptSequenceCounter.next_receipt_number()
        super().save(*args, **kwargs)
