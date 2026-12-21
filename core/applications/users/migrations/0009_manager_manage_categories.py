"""
Managers can create products, so they need to manage product categories too. Give
MANAGE_CATEGORIES to every existing system Manager role. New organizations get it from
DEFAULT_ROLE_PERMISSIONS. Reversing removes it from Manager roles only.
"""

from django.db import migrations

CODE = "MANAGE_CATEGORIES"
GRANTED_TO = ("manager",)


def grant(apps, schema_editor):
    Permission = apps.get_model("users", "Permission")
    Role = apps.get_model("users", "Role")
    RolePermission = apps.get_model("users", "RolePermission")

    permission = Permission.objects.filter(code=CODE).first()
    if permission is None:  # catalogue not seeded yet (fresh database): seeding grants it
        return
    RolePermission.objects.bulk_create(
        [RolePermission(role=role, permission=permission)
         for role in Role.objects.filter(is_system=True, slug__in=GRANTED_TO)],
        ignore_conflicts=True,
    )


def revoke(apps, schema_editor):
    RolePermission = apps.get_model("users", "RolePermission")
    RolePermission.objects.filter(
        permission__code=CODE, role__is_system=True, role__slug__in=GRANTED_TO,
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0008_organization_invoice_reminder_interval_days_and_more"),
    ]

    operations = [
        migrations.RunPython(grant, revoke),
    ]
