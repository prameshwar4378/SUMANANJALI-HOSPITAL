from django.db import migrations


RX_CATALOG_FEATURES = ("prescriptions.medicines", "prescriptions.medicine_groups")


def grant_medicine_catalog_features(apps, schema_editor):
    """Enable seeded Dental/Eye admins and doctors to manage unit-scoped medicines and protocol groups."""
    DynamicRole = apps.get_model("accounts", "DynamicRole")
    for role in DynamicRole.objects.filter(
        name__in=[
            "Dental Hospital Super Admin",
            "Eye Hospital Super Admin",
            "Dentist",
            "Ophthalmologist",
        ]
    ):
        feats = list(role.features or [])
        changed = False
        for key in RX_CATALOG_FEATURES:
            if key not in feats:
                feats.append(key)
                changed = True
        if changed:
            role.features = feats
            role.save(update_fields=["features"])


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0005_grant_doctor_billing_features"),
    ]

    operations = [
        migrations.RunPython(grant_medicine_catalog_features, migrations.RunPython.noop),
    ]
