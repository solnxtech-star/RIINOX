"""
The organization audit log (Activity and audit page): owner-only access, rows, filters,
detail with what changed, Excel/PDF export, and sign-in events.
"""

from __future__ import annotations

from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.notification.audit import presenter
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.audit.services import record
from core.applications.notification.models import AuditLog
from core.applications.users.models import Membership
from core.applications.users.models import User
from core.applications.users.services import seed_default_roles

PASSWORD = "Pa55-word-long!"


class AuditLogTestBase(TestCase):
    def setUp(self):
        cache.clear()
        self.org = OrganizationFactory()
        self.org.timezone = "Africa/Lagos"
        self.org.save(update_fields=["timezone"])
        roles = seed_default_roles(self.org)
        self.owner = User.objects.create_user(email="owner@shop.ng", password=PASSWORD, is_verified=True,
                                              name="Ngozi Owner")
        Membership.objects.create(user=self.owner, organization=self.org, role=roles["owner"], is_active=True)
        self.admin = User.objects.create_user(email="admin@shop.ng", password=PASSWORD, is_verified=True,
                                              name="Tunde Admin")
        Membership.objects.create(user=self.admin, organization=self.org, role=roles["administrator"],
                                  is_active=True)
        self.manager = User.objects.create_user(email="chidi@shop.ng", password=PASSWORD, is_verified=True,
                                                name="Chidi Manager")
        Membership.objects.create(user=self.manager, organization=self.org, role=roles["manager"], is_active=True)

        self.base = f"/api/organizations/{self.org.pk}/audit-logs/"
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def _event(self, action, actor=None, *, resource=None, previous=None, new=None, reason=""):
        return record(action=action, organization=self.org, actor=actor or self.manager, resource=resource,
                      previous_values=previous, new_values=new, reason=reason)


def _shift(queryset, days):
    """Test-only: move events back in time (audit rows refuse normal updates)."""
    from django.db.models.query import QuerySet

    return QuerySet.update(queryset, created_at=timezone.now() - timedelta(days=days))


class AccessTests(AuditLogTestBase):
    def test_only_the_owner_sees_the_log(self):
        self._event(AuditAction.CUSTOMER_CREATED)
        self.assertEqual(self.client.get(self.base).status_code, 200)
        for user in (self.admin, self.manager):
            client = APIClient()
            client.force_authenticate(user)
            self.assertEqual(client.get(self.base).status_code, 403, user.email)

    def test_other_organizations_are_hidden(self):
        other = OrganizationFactory()
        record(action=AuditAction.CUSTOMER_CREATED, organization=other, actor=self.manager)
        self.assertEqual(self.client.get(self.base).json()["count"], 0)
        self.assertEqual(self.client.get(f"/api/organizations/{other.pk}/audit-logs/").status_code, 404)

    def test_read_only(self):
        self.assertEqual(self.client.post(self.base, {}, format="json").status_code, 405)


class ListAndFilterTests(AuditLogTestBase):
    def test_row_shape(self):
        self._event(AuditAction.EXPENSE_RECORDED, new={"title": "Diesel", "amount": "15000.00"})
        row = self.client.get(self.base).json()["results"][0]
        self.assertEqual(row["actor"]["name"], "Chidi Manager")
        self.assertEqual(row["actor"]["role"], "Manager")
        self.assertEqual(row["module"], "expenses")
        self.assertEqual(row["action_label"], "Expense recorded")
        self.assertEqual(row["kind"], "create")
        self.assertEqual(row["message"], "Chidi Manager recorded expense Diesel (₦15,000.00)")
        self.assertTrue(row["occurred_at"].endswith("+01:00"))  # Lagos time

    def test_filters(self):
        self._event(AuditAction.INVOICE_VOIDED, reason="Wrong customer")
        self._event(AuditAction.CUSTOMER_CREATED, actor=self.admin)
        old = self._event(AuditAction.PRODUCT_CREATED)
        _shift(AuditLog.objects.filter(pk=old.pk), 40)

        def count(**params):
            response = self.client.get(self.base, params)
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()["count"]

        self.assertEqual(count(), 3)
        self.assertEqual(count(module="invoices"), 1)
        self.assertEqual(count(kind="delete"), 1)
        self.assertEqual(count(user=self.admin.pk), 1)
        self.assertEqual(count(action="customer.created"), 1)
        self.assertEqual(count(search="wrong cust"), 1)
        self.assertEqual(count(search="tunde"), 1)
        self.assertEqual(count(period="last_30_days"), 2)
        self.assertEqual(count(period="last_90_days"), 3)

        today = timezone.now().date().isoformat()
        self.assertEqual(count(date_from=today, date_to=today), 2)
        self.assertEqual(self.client.get(self.base, {"period": "fortnight"}).status_code, 400)
        self.assertEqual(self.client.get(self.base, {"module": "nope"}).status_code, 400)
        self.assertEqual(self.client.get(self.base, {"date_from": "12/12/2026"}).status_code, 400)

    def test_filter_options(self):
        body = self.client.get(f"{self.base}filters/").json()
        self.assertEqual({u["email"] for u in body["users"]}, {"owner@shop.ng", "admin@shop.ng", "chidi@shop.ng"})
        self.assertIn("security", {m["value"] for m in body["modules"]})
        self.assertIn("auth.login_failed", {a["value"] for a in body["actions"]})
        self.assertEqual(body["export"]["file_types"], ["xlsx", "pdf"])


class DetailTests(AuditLogTestBase):
    def test_what_changed(self):
        log = self._event(AuditAction.EXPENSE_UPDATED, resource=self.manager,
                          previous={"title": "Diesl", "notes": "same"}, new={"title": "Diesel", "notes": "same"})
        body = self.client.get(f"{self.base}{log.pk}/").json()
        self.assertEqual(body["changes"], [{"field": "title", "label": "Title", "before": "Diesl", "after": "Diesel"}])
        self.assertTrue(body["has_changes"])

    def test_unknown_or_foreign_event_is_404(self):
        other = record(action=AuditAction.CUSTOMER_CREATED, organization=OrganizationFactory(), actor=self.manager)
        self.assertEqual(self.client.get(f"{self.base}{other.pk}/").status_code, 404)
        self.assertEqual(self.client.get(f"{self.base}not-an-id/").status_code, 404)


class ExportTests(AuditLogTestBase):
    def test_excel_and_pdf_and_the_export_is_recorded(self):
        self._event(AuditAction.EXPENSE_RECORDED, new={"title": "Diesel", "amount": "15000.00"})
        xlsx = self.client.get(f"{self.base}export/", {"file_type": "xlsx", "period": "today"})
        self.assertEqual(xlsx.status_code, 200)
        self.assertTrue(xlsx.content.startswith(b"PK"))  # a zip, i.e. an .xlsx
        self.assertIn("attachment;", xlsx["Content-Disposition"])

        pdf = self.client.get(f"{self.base}export/", {"file_type": "pdf"})
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b"%PDF"))

        exported = AuditLog.objects.filter(action=AuditAction.AUDIT_LOG_EXPORTED, organization=self.org)
        self.assertEqual(exported.count(), 2)
        self.assertEqual(exported.order_by("created_at").first().metadata["filters"], {"period": "today"})

    def test_bad_type_and_non_owner(self):
        self.assertEqual(self.client.get(f"{self.base}export/", {"file_type": "csv"}).status_code, 400)
        client = APIClient()
        client.force_authenticate(self.admin)
        self.assertEqual(client.get(f"{self.base}export/", {"file_type": "pdf"}).status_code, 403)


class SignInEventTests(AuditLogTestBase):
    def _login(self, password, email="chidi@shop.ng"):
        return APIClient().post("/api/auth/jwt/login/", {"email": email, "password": password}, format="json",
                                headers={"user-agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/131.0"})

    def test_sign_in_failed_sign_in_and_sign_out_are_recorded(self):
        self.assertEqual(self._login("wrong-password").status_code, 401)
        self.assertEqual(self._login("wrong", email="nobody@shop.ng").status_code, 401)  # no account: not recorded
        response = self._login(PASSWORD)
        self.assertEqual(response.status_code, 200, response.content)

        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.json()['access']}")
        self.assertEqual(client.post("/api/users/logout/", {}, format="json").status_code, 204)

        rows = self.client.get(self.base, {"module": "security"}).json()["results"]
        self.assertEqual([r["action"] for r in rows], ["auth.logout", "auth.login", "auth.login_failed"])
        failed = rows[-1]
        self.assertEqual(failed["message"], "Failed sign-in attempt for chidi@shop.ng")
        self.assertEqual(failed["kind"], "security")
        self.assertEqual(rows[1]["device"], "Chrome on Windows")

    def test_sign_in_is_recorded_in_every_organization_of_the_user(self):
        other = OrganizationFactory()
        Membership.objects.create(user=self.manager, organization=other,
                                  role=seed_default_roles(other)["manager"], is_active=True)
        self.assertEqual(self._login(PASSWORD).status_code, 200)
        logins = AuditLog.objects.filter(action=AuditAction.AUTH_LOGIN, actor=self.manager)
        def plain(pk):
            return str(pk).replace("-", "")

        self.assertEqual({plain(log.organization_id) for log in logins}, {plain(self.org.pk), plain(other.pk)})


class PresenterTests(TestCase):
    def test_labels_kinds_devices(self):
        self.assertEqual(presenter.action_label("purchase_invoice.voided"), "Supplier invoice voided")
        self.assertEqual(presenter.kind_of("invoice.confirmed"), "approve")
        self.assertEqual(presenter.kind_of("membership.role_changed"), "update")
        self.assertEqual(presenter.device("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Safari/604.1"), "Safari on iPhone")
        self.assertEqual(presenter.device("PostmanRuntime/7.39"), "API client")
