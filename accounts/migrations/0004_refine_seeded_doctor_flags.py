from django.db import migrations


def refine_seeded_doctor_flags(apps, schema_editor):
    DynamicRole = apps.get_model("accounts", "DynamicRole")
    User = apps.get_model("accounts", "User")

    for role_name in ("Dental Hospital Super Admin", "Eye Hospital Super Admin", "Optometrist"):
        for role in DynamicRole.objects.filter(name=role_name):
            feats = list(role.features or [])
            if "appointments.is_doctor" in feats:
                role.features = [f for f in feats if f != "appointments.is_doctor"]
                role.save(update_fields=["features"])

    for dev in User.objects.filter(username="developer", is_developer=True):
        feats = list(dev.granted_features or [])
        if "appointments.is_doctor" in feats:
            dev.granted_features = [f for f in feats if f != "appointments.is_doctor"]
            dev.save(update_fields=["granted_features"])


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0003_remove_user_role_user_granted_features_and_more"),
    ]

    operations = [
        migrations.RunPython(refine_seeded_doctor_flags, migrations.RunPython.noop),
    ]
