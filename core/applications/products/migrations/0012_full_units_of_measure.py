"""
The full, closed list of units of measure. Choices only: no table changes, no data changes.
"Other" stays valid so older products still load; the API no longer offers or accepts it.
"""

from django.db import migrations, models

UNITS = [
    ("pcs", "Piece(s)"), ("pair", "Pair"), ("set", "Set"), ("dozen", "Dozen"),
    ("mg", "Milligram"), ("g", "Gram"), ("kg", "Kilogram"), ("tonne", "Tonne"), ("oz", "Ounce"),
    ("lb", "Pound"),
    ("ml", "Millilitre"), ("cl", "Centilitre"), ("l", "Litre"), ("gal", "Gallon"), ("m3", "Cubic metre"),
    ("mm", "Millimetre"), ("cm", "Centimetre"), ("m", "Metre"), ("in", "Inch"), ("ft", "Foot"),
    ("yd", "Yard"),
    ("sqm", "Square metre"), ("sqft", "Square foot"),
    ("hr", "Hour"), ("day", "Day"), ("week", "Week"), ("month", "Month"), ("session", "Session"),
    ("box", "Box"), ("pack", "Pack"), ("carton", "Carton"), ("case", "Case"), ("crate", "Crate"),
    ("bag", "Bag"), ("sack", "Sack"), ("bottle", "Bottle"), ("can", "Can"), ("tin", "Tin"),
    ("jar", "Jar"), ("sachet", "Sachet"), ("tube", "Tube"), ("roll", "Roll"), ("sheet", "Sheet"),
    ("bundle", "Bundle"), ("bale", "Bale"), ("tray", "Tray"), ("bucket", "Bucket"),
    ("jerrycan", "Jerrycan"), ("drum", "Drum"), ("keg", "Keg"), ("pallet", "Pallet"), ("plate", "Plate"),
    ("mudu", "Mudu"), ("derica", "Derica"), ("paint", "Paint (bucket)"), ("congo", "Congo"),
    ("trip", "Trip (truck load)"),
    ("other", "Other"),
]


class Migration(migrations.Migration):

    dependencies = [
        ("products", "0011_trigram_search_indexes"),
    ]

    operations = [
        migrations.AlterField(
            model_name="product",
            name="unit_of_measurement",
            field=models.CharField(
                choices=UNITS, default="pcs", max_length=10,
                help_text="Unit stock quantities for this product are counted in.",
            ),
        ),
        migrations.AlterField(
            model_name="product",
            name="low_stock_alert_unit",
            field=models.CharField(
                blank=True, choices=UNITS, max_length=50, null=True,
                help_text="The unit for the low stock alert (e.g. 'carton'). If not set, defaults to base unit.",
            ),
        ),
        migrations.AlterField(
            model_name="productunitconversion",
            name="unit_name",
            field=models.CharField(
                choices=UNITS, max_length=10, help_text="Name of the alternative unit, e.g. 'carton'.",
            ),
        ),
    ]
