"""
Drop the tables of the removed `rest_framework_simplejwt.token_blacklist` app.

Sign-in sessions moved to Redis (users.sessions) and the app left INSTALLED_APPS, but its
tables stayed in databases that had it. Their rows point at users, and Django no longer
knows to delete them first, so deleting a user who had ever signed in failed with
"FOREIGN KEY constraint failed" (e.g. from the Django admin). Nothing reads these tables.

Safe on any database: IF EXISTS skips databases that never had them (fresh installs, tests).
"""

from django.db import migrations


def drop_tables(apps, schema_editor):
    existing = set(schema_editor.connection.introspection.table_names())
    quote = schema_editor.quote_name
    # Child first: blacklistedtoken points at outstandingtoken.
    for table in ("token_blacklist_blacklistedtoken", "token_blacklist_outstandingtoken"):
        if table in existing:
            schema_editor.execute(f"DROP TABLE {quote(table)}")
    # Forget the app's migrations too, so reinstalling it one day would recreate the tables.
    schema_editor.execute("DELETE FROM django_migrations WHERE app = %s", ["token_blacklist"])


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0004_organization_default_tax_rate_and_more"),
    ]

    operations = [
        migrations.RunPython(drop_tables, migrations.RunPython.noop),
    ]
