from django.db import migrations


DOCTOR_BILLING_FEATURES = ("billing.orders", "billing.invoices", "billing.create_invoice")


def grant_doctor_billing_features(apps, schema_editor):
    """Enable seeded Dentist and Ophthalmologist roles to send orders to billing counter or generate invoices."""
    DynamicRole = apps.get_model("accounts", "DynamicRole")
    for role in DynamicRole.objects.filter(name__in=["Dentist", "Ophthalmologist"]):
        feats = list(role.features or [])
        changed = False
        for key in DOCTOR_BILLING_FEATURES:
            if key not in feats:
                feats.append(key)
                changed = True
        if changed:
            role.features = feats
            role.save(update_fields=["features"])


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0004_refine_seeded_doctor_flags"),
    ]

    operations = [
        migrations.RunPython(grant_doctor_billing_features, migrations.RunPython.noop),
    ]
