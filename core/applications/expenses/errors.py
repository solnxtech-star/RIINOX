from __future__ import annotations

from rest_framework import status

from core.helper.custom_exceptions import DomainError


class ExpenseAlreadyVoid(DomainError):
    code = "EXPENSE_ALREADY_VOID"
    default_message = "This expense has already been voided."
    status_code = status.HTTP_409_CONFLICT


class ExpenseNotEditable(DomainError):
    code = "EXPENSE_NOT_EDITABLE"
    default_message = "A voided expense can't be edited."
    status_code = status.HTTP_409_CONFLICT


class ExpenseEditNotAllowed(DomainError):
    code = "EXPENSE_EDIT_NOT_ALLOWED"
    default_message = "Only the person who recorded this expense, or an Owner or Administrator, can edit it."
    status_code = status.HTTP_403_FORBIDDEN


class ExpenseDateInFuture(DomainError):
    code = "EXPENSE_DATE_IN_FUTURE"
    default_message = "An expense can't be dated in the future."
