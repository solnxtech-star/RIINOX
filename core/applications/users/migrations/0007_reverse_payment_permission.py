"""
REVERSE_PAYMENT (undo a recorded customer or supplier payment): add it to the permission
catalog and give it to every existing Administrator role. Owners hold every permission
already. New organizations get it from DEFAULT_ROLE_PERMISSIONS when their roles are seeded.
"""

from django.db import migrations

CODE = "REVERSE_PAYMENT"
GRANTED_TO = ("administrator",)


def add_permission(apps, schema_editor):
    Permission = apps.get_model("users", "Permission")
    Role = apps.get_model("users", "Role")
    RolePermission = apps.get_model("users", "RolePermission")

    permission, _created = Permission.objects.update_or_create(
        code=CODE, defaults={"name": "Reverse Payment", "module": "payments"},
    )
    RolePermission.objects.bulk_create(
        [RolePermission(role=role, permission=permission)
         for role in Role.objects.filter(is_system=True, slug__in=GRANTED_TO)],
        ignore_conflicts=True,
    )


def remove_permission(apps, schema_editor):
    apps.get_model("users", "Permission").objects.filter(code=CODE).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0006_stored_file_sizes"),
    ]

    operations = [
        migrations.RunPython(add_permission, remove_permission),
    ]
