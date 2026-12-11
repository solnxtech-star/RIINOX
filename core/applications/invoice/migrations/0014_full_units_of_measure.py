"""The full, closed list of units of measure. Choices only: no table changes, no data changes."""

from importlib import import_module

from django.db import migrations, models

UNITS = import_module("core.applications.products.migrations.0012_full_units_of_measure").UNITS


class Migration(migrations.Migration):

    dependencies = [
        ("invoice", "0013_stored_file_sizes"),
        ("products", "0012_full_units_of_measure"),
    ]

    operations = [
        migrations.AlterField(
            model_name="invoiceitem",
            name="unit_name",
            field=models.CharField(choices=UNITS, default="pcs", max_length=10),
        ),
    ]
