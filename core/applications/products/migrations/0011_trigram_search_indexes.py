"""
Search-as-you-type on large catalogues (PostgreSQL only; nothing happens on other databases).

The product/variant search (?search=, also what a barcode scan at the till goes through) is a
case-insensitive "contains" over name, SKU and barcode, which Django sends as
UPPER(col::text) LIKE UPPER('%term%'). A normal index can't serve that; a trigram (pg_trgm) GIN
index on exactly that expression can, so typing "amox" in an 80,000-product pharmacy no longer
reads every product. Terms under 3 characters still scan (trigrams need 3). Exact barcode
lookups keep using the existing barcode btree index.
"""

from django.db import migrations

INDEXES = (
    ("product_name_trgm_idx", "products_product", "name"),
    ("product_sku_trgm_idx", "products_product", "sku"),
    ("product_barcode_trgm_idx", "products_product", "barcode"),
    ("variant_name_trgm_idx", "products_productvariant", "name"),
    ("variant_sku_trgm_idx", "products_productvariant", "sku"),
    ("variant_barcode_trgm_idx", "products_productvariant", "barcode"),
)


def create(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    for name, table, column in INDEXES:
        schema_editor.execute(
            f'CREATE INDEX IF NOT EXISTS "{name}" ON "{table}" USING gin ((UPPER("{column}"::text)) gin_trgm_ops)'
        )


def drop(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    for name, _table, _column in INDEXES:
        schema_editor.execute(f'DROP INDEX IF EXISTS "{name}"')


class Migration(migrations.Migration):
    dependencies = [("products", "0010_stored_file_sizes")]
    operations = [migrations.RunPython(create, drop)]
