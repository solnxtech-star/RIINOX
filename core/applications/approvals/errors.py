from __future__ import annotations

from rest_framework import status

from core.helper.custom_exceptions import DomainError


class ApprovalNotFound(DomainError):
    code = "APPROVAL_NOT_FOUND"
    default_message = "Approval request not found."
    status_code = status.HTTP_404_NOT_FOUND


class ApprovalNotPending(DomainError):
    code = "APPROVAL_NOT_PENDING"
    default_message = "This request has already been decided or withdrawn."
    status_code = status.HTTP_409_CONFLICT


class CannotDecideOwnRequest(DomainError):
    code = "CANNOT_DECIDE_OWN_REQUEST"
    default_message = "Someone else has to decide your request."
    status_code = status.HTTP_403_FORBIDDEN


class NotAnApprover(DomainError):
    code = "NOT_AN_APPROVER"
    default_message = "You can't decide this request."
    status_code = status.HTTP_403_FORBIDDEN


class ApprovalNotRequired(DomainError):
    code = "APPROVAL_NOT_REQUIRED"
    default_message = "This doesn't need approval."
    status_code = status.HTTP_400_BAD_REQUEST


class ApprovalAlreadyPending(DomainError):
    code = "APPROVAL_ALREADY_PENDING"
    default_message = "There is already a request waiting for a decision."
    status_code = status.HTTP_409_CONFLICT


class PurchaseApprovalRequired(DomainError):
    code = "PURCHASE_APPROVAL_REQUIRED"
    default_message = "This purchase order needs approval first."
    status_code = status.HTTP_409_CONFLICT
