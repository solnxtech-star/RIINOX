"""The Django admin's user list shows each user's organizations and finds users by organization name."""

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from core.applications.inventory.tests.factories import OrganizationFactory
from core.applications.users.models import Membership
from core.applications.users.models import User
from core.applications.users.services import seed_default_roles

PASSWORD = "Pa55-word-long!"
URL = "/admin/users/user/"


class UserAdminOrganizationsTests(TestCase):
    def setUp(self):
        self.org = OrganizationFactory(name="Mama Ngozi Stores")
        self.roles = seed_default_roles(self.org)
        self.client.force_login(User.objects.create_superuser(email="root@shop.ng", password=PASSWORD))

    def _member(self, index, role="owner", is_active=True):
        user = User.objects.create_user(email=f"user{index}@shop.ng", password=PASSWORD)
        Membership.objects.create(user=user, organization=self.org, role=self.roles[role], is_active=is_active)
        return user

    def test_list_shows_organization_and_role(self):
        self._member(1)
        self._member(2, role="sales-representative", is_active=False)
        response = self.client.get(URL)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Mama Ngozi Stores (Owner)")
        self.assertContains(response, "Mama Ngozi Stores (Sales Representative) [inactive]")

    def test_search_by_organization_name(self):
        for index in range(3):
            self._member(index)
        User.objects.create_user(email="loner@shop.ng", password=PASSWORD)
        response = self.client.get(URL, {"q": "Mama Ngozi"})
        self.assertEqual(response.context["cl"].result_count, 3)

    def test_query_count_does_not_grow_with_users(self):
        self._member(0)
        with CaptureQueriesContext(connection) as few:
            self.client.get(URL)
        for index in range(1, 12):
            self._member(index)
        with CaptureQueriesContext(connection) as many:
            self.client.get(URL)
        self.assertEqual(len(few), len(many))
