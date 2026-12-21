from __future__ import annotations

from rest_framework import status

from core.helper.custom_exceptions import DomainError


class PaymentMethodNotAllowed(DomainError):
    code = "PAYMENT_METHOD_NOT_ALLOWED"
    default_message = "Your role can't take this payment method."
    status_code = status.HTTP_403_FORBIDDEN


class DiscountNeedsApproval(DomainError):
    code = "DISCOUNT_NEEDS_APPROVAL"
    default_message = "This discount needs a manager's approval."
    status_code = status.HTTP_403_FORBIDDEN


class TaxCategoryInUse(DomainError):
    code = "TAX_CATEGORY_IN_USE"
    default_message = "Products use this tax category. Move them first, or make it inactive."
    status_code = status.HTTP_409_CONFLICT
