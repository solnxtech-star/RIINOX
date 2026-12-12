"""
Sign-in events for the audit log (auth.login, auth.login_failed, auth.logout).

Signing in isn't tied to one organization, so the event is written once for every
organization the user is an active member of: each Owner sees their own team's
sign-ins and nobody else's. Failed attempts are only recorded for real accounts
(a typo'd email that matches nobody belongs to no organization).

Never raises: a sign-in must not fail because the audit write did.
"""

from __future__ import annotations

import logging
from typing import Any

from django.db import connection
from django.db import transaction

from core.applications.notification.audit.action import AuditAction
from core.applications.notification.audit.context import AuditContext
from core.applications.notification.audit.services import record

logger = logging.getLogger(__name__)


def _organizations(user) -> list[Any]:
    from core.applications.users.models import Membership

    return [
        m.organization
        for m in Membership.objects.effective().filter(user=user, organization__is_active=True)
        .select_related("organization")
    ]


def record_auth_event(user, action: str, *, request=None, metadata: dict | None = None) -> None:
    if user is None:
        return
    context = AuditContext.from_request(request) if request is not None else AuditContext()
    try:
        with transaction.atomic():  # a savepoint: a failed write never breaks the sign-in
            for organization in _organizations(user):
                record(action=action, organization=organization, actor=user, resource=user,
                       metadata=metadata or {}, context=context)
    except Exception:  # noqa: BLE001
        logger.exception("audit.auth_event_failed", extra={"action": action, "user_id": user.pk})


def record_failed_login(email: str, *, request=None) -> None:
    """A wrong password on a real, active account."""
    from core.applications.users.models import User

    user = User.objects.filter(email__iexact=(email or "").strip(), is_active=True).first()
    record_auth_event(user, AuditAction.AUTH_LOGIN_FAILED, request=request, metadata={"method": "password"})


def keep_after_error_response() -> None:
    """
    Requests run in one transaction (ATOMIC_REQUESTS) and an error response rolls it
    back, which would erase the failed-sign-in event (and the failed-login alert).
    Called after the 401 response is built: nothing else was written by that request.
    """
    if connection.in_atomic_block:
        transaction.set_rollback(False)
