"""
Customer search (?search=, the customer picker at the till) on PostgreSQL: trigram GIN indexes
on the exact expression Django's icontains uses, UPPER(col::text). Nothing on other databases.
"""

from django.db import migrations

INDEXES = (
    ("customer_name_trgm_idx", "name"),
    ("customer_company_trgm_idx", "company_name"),
    ("customer_email_trgm_idx", "email"),
    ("customer_phone_trgm_idx", "phone"),
)


def create(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    table = apps.get_model("customers", "Customer")._meta.db_table
    for name, column in INDEXES:
        schema_editor.execute(
            f'CREATE INDEX IF NOT EXISTS "{name}" ON "{table}" USING gin ((UPPER("{column}"::text)) gin_trgm_ops)'
        )


def drop(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    for name, _column in INDEXES:
        schema_editor.execute(f'DROP INDEX IF EXISTS "{name}"')


class Migration(migrations.Migration):
    dependencies = [("customers", "0003_customer_is_walk_in")]
    operations = [migrations.RunPython(create, drop)]
