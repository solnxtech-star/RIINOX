"""
Receipt numbers from PostgreSQL sequences (ReceiptSequenceCounter.next_receipt_number): one
sequence per year that already has receipts, continuing exactly where the counter row stopped,
so no number is ever handed out twice. Later years create their sequence on first use.
Other databases (SQLite in tests) keep using the counter table, so this does nothing there.
"""

from django.db import migrations


def create_sequences(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    Counter = apps.get_model("payment", "ReceiptSequenceCounter")
    for year, last in Counter.objects.values_list("year", "last_sequence"):
        name = f"payment_receipt_seq_{int(year)}"
        schema_editor.execute(f'CREATE SEQUENCE IF NOT EXISTS "{name}" START WITH 1')
        if last:
            # setval(n): the next nextval() returns n + 1.
            schema_editor.execute("SELECT setval(%s, %s)", [name, int(last)])


def drop_sequences(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    Counter = apps.get_model("payment", "ReceiptSequenceCounter")
    with schema_editor.connection.cursor() as cursor:
        # Hand the numbers back to the counter rows before dropping the sequences.
        for year in Counter.objects.values_list("year", flat=True):
            name = f"payment_receipt_seq_{int(year)}"
            cursor.execute("SELECT last_value FROM pg_sequences WHERE sequencename = %s", [name])
            row = cursor.fetchone()
            if row and row[0] is not None:
                Counter.objects.filter(year=year).update(last_sequence=int(row[0]))
            schema_editor.execute(f'DROP SEQUENCE IF EXISTS "{name}"')


class Migration(migrations.Migration):
    dependencies = [("payment", "0006_invoicepayment_invpay_received_live_idx")]

    operations = [migrations.RunPython(create_sequences, drop_sequences)]
