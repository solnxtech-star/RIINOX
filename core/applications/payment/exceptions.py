from __future__ import annotations

from rest_framework import status

from core.helper.custom_exceptions import DomainError


class PaymentError(DomainError):
    """Base class for every business-rule failure in the payment domain."""

    code = "PAYMENT_ERROR"
    default_message = "The payment operation could not be completed."


class PaymentValidationError(PaymentError):
    """The payment data itself is wrong: a bad amount, method or date."""

    code = "PAYMENT_VALIDATION_ERROR"
    default_message = "Payment validation failed."
    status_code = status.HTTP_400_BAD_REQUEST


class InvoiceNotPayableError(PaymentValidationError):
    """The invoice's status (draft, void, fully paid...) does not allow a payment."""

    code = "INVOICE_NOT_PAYABLE"
    default_message = "This invoice cannot take a payment in its current status."
    status_code = status.HTTP_409_CONFLICT


class PaymentExceedsBalanceError(PaymentValidationError):
    """A non-cash amount above what is still owed. Overpayment is never recorded."""

    code = "PAYMENT_EXCEEDS_BALANCE"
    default_message = "The payment is more than the invoice balance."
    status_code = status.HTTP_409_CONFLICT


class PaymentNotReversibleError(PaymentError):
    """The payment can't be reversed (refunded money against it, or its invoice is void)."""

    code = "PAYMENT_NOT_REVERSIBLE"
    default_message = "This payment can't be reversed."
    status_code = status.HTTP_409_CONFLICT


class PaymentNotFoundError(PaymentError):
    code = "PAYMENT_NOT_FOUND"
    default_message = "Payment not found."
    status_code = status.HTTP_404_NOT_FOUND


class DuplicatePaymentReferenceError(PaymentError):
    """The reference already identifies a different payment."""

    code = "DUPLICATE_PAYMENT_REFERENCE"
    default_message = "This payment reference has already been used for another payment."
    status_code = status.HTTP_409_CONFLICT
