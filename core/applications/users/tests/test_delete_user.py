"""A superuser can delete a user from the Django admin, including databases that still had the
old token_blacklist tables (migration users.0005 drops them)."""

from importlib import import_module

from django.db import connection
from django.test import TestCase

from core.applications.users.models import User

PASSWORD = "Pa55-word-long!"


class _Editor:
    """Just what drop_tables uses. SQLite can't open a real schema editor inside a test transaction."""

    connection = connection
    quote_name = staticmethod(connection.ops.quote_name)

    @staticmethod
    def execute(sql, params=()):
        with connection.cursor() as cursor:
            cursor.execute(sql, params)


drop_tables =import_module("core.applications.users.migrations.0005_drop_obsolete_token_blacklist_tables").drop_tables


class AdminDeleteUserTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser(email="root@shop.ng", password=PASSWORD))
        self.user = User.objects.create_user(email="leaver@shop.ng", password=PASSWORD)

    def _delete(self):
        return self.client.post(f"/admin/users/user/{self.user.pk}/delete/", {"post": "yes"})

    def test_superuser_deletes_a_user(self):
        self.assertEqual(self._delete().status_code, 302)
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())

    def test_leftover_token_tables_are_dropped_so_delete_works(self):
        # What production looked like: the old app's table, with a row pointing at the user.
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE TABLE token_blacklist_outstandingtoken "
                f"(id integer primary key, user_id integer REFERENCES {User._meta.db_table}(id))"
            )
            cursor.execute("INSERT INTO token_blacklist_outstandingtoken (id, user_id) VALUES (1, %s)", [self.user.pk])

        drop_tables(None, _Editor())

        self.assertNotIn("token_blacklist_outstandingtoken", connection.introspection.table_names())
        self.assertEqual(self._delete().status_code, 302)
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())

    def test_migration_is_safe_when_the_tables_never_existed(self):
        drop_tables(None, _Editor())  # no error
